"""SpecGuard AI v2 — Pharma & Chemical Incoming Quality Control (IQC) SaaS Workbench."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from PIL import Image

from engine.auth import (
    ADMIN_COOKIE_NAME,
    DEMO_CLIENT_COMPANY,
    DEMO_CLIENT_EMAIL,
    DEMO_CLIENT_LOCATION,
    DEMO_CLIENT_NAME,
    DEMO_CLIENT_ROLE,
    DEMO_CLIENT_TENANT_ID,
    PUBLIC_TENANT_ID,
    SESSION_COOKIE_NAME,
)
from engine.chases import ChaseStore, build_demo_corrected_coa
from engine.extractor import CoAExtractor
from engine.packets import render_disposition_packet_html
from engine.samples import DEMO_COA_CASES, HISTORICAL_BATCHES, SEED_SUPPLIER_HISTORY
from engine.spec_builder import SpecBuilder, normalize_spec_dict
from engine.verifier import (
    DEFAULT_MASTER_SPECS,
    build_chase_templates,
    build_erp_release_payload,
    compute_supplier_scorecards,
    verify_coa_against_spec,
)


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = DATA_DIR / "cache"
SPECS_FILE = DATA_DIR / "master_specs.json"
AUDIT_FILE = DATA_DIR / "audit_log.jsonl"
DB_FILE = DATA_DIR / "specguard.db"
IST_TZ = timezone(timedelta(hours=5, minutes=30))

app = FastAPI(
    title="SpecGuard AI — Pharma & Chemical IQC Workbench",
    description="Automated Supplier CoA & Multi-Doc IQC Bundle verification, Predictive Supplier Scorecards, 21 CFR Part 11 E-Sign, SAP QM Export, and Supplier Pre-Shipment Portal.",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

extractor = CoAExtractor()
spec_builder = SpecBuilder(extractor)
chase_store = ChaseStore(DB_FILE)

# Seed public sandbox chase + Sample Enterprise Client workspace (Taloja Formulations Pvt. Ltd.)
try:
    _d = DEMO_COA_CASES["paracetamol_vendor_trap"]
    _sp = DEFAULT_MASTER_SPECS[_d["spec_id"]]
    _rep = verify_coa_against_spec(_d["coa"], _sp, HISTORICAL_BATCHES.get(_d["spec_id"], []), _d.get("iqc_bundle"))
    chase_store.seed_demo_if_empty(_sp, _d["coa"], _rep)

    _d_clean = DEMO_COA_CASES["mcc_clean_release"]
    _sp_clean = DEFAULT_MASTER_SPECS[_d_clean["spec_id"]]
    _rep_clean = verify_coa_against_spec(
        _d_clean["coa"], _sp_clean, HISTORICAL_BATCHES.get(_d_clean["spec_id"], []), _d_clean.get("iqc_bundle")
    )
    chase_store.ensure_demo_client(_sp, _d["coa"], _rep, _sp_clean, _d_clean["coa"], _rep_clean)
except Exception:
    pass


def _now_ist() -> str:
    return datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S IST")


def _resolve_tenant(request: Request) -> Tuple[str, Optional[Dict[str, Any]]]:
    tok = request.cookies.get(SESSION_COOKIE_NAME)
    if tok:
        tenant = chase_store.get_session_tenant(tok)
        if tenant:
            return tenant["tenant_id"], tenant
    return PUBLIC_TENANT_ID, None


def _is_admin(request: Request) -> bool:
    expected = (os.environ.get("SPECGUARD_ADMIN_TOKEN") or "").strip()
    if not expected:
        return False
    provided = (
        request.headers.get("X-Admin-Token")
        or request.query_params.get("token")
        or request.cookies.get(ADMIN_COOKIE_NAME)
        or ""
    ).strip()
    return bool(provided and provided == expected)


def _set_session_cookie(resp: Response, token: str) -> None:
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=7 * 24 * 3600,
        path="/",
    )


def _load_specs(tenant_id: str = PUBLIC_TENANT_ID) -> Dict[str, Dict[str, Any]]:
    specs = json.loads(json.dumps(DEFAULT_MASTER_SPECS))
    if tenant_id == PUBLIC_TENANT_ID and SPECS_FILE.is_file():
        try:
            custom = json.loads(SPECS_FILE.read_text(encoding="utf-8"))
            if isinstance(custom, dict):
                specs.update(custom)
        except Exception:
            pass
    try:
        specs.update(chase_store.load_tenant_specs(tenant_id))
    except Exception:
        pass
    return specs


def _save_spec(spec: Dict[str, Any], tenant_id: str = PUBLIC_TENANT_ID) -> None:
    chase_store.save_tenant_spec(tenant_id, spec)
    if tenant_id == PUBLIC_TENANT_ID:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        existing: Dict[str, Any] = {}
        if SPECS_FILE.is_file():
            try:
                existing = json.loads(SPECS_FILE.read_text(encoding="utf-8"))
            except Exception:
                existing = {}
        existing[spec["spec_id"]] = spec
        tmp = SPECS_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SPECS_FILE)


def _append_audit(entry: Dict[str, Any], tenant_id: str = PUBLIC_TENANT_ID) -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "audit_id": entry.get("audit_id") or f"AUD-{uuid.uuid4().hex[:8].upper()}",
        "tenant_id": entry.get("tenant_id") or tenant_id or PUBLIC_TENANT_ID,
        "timestamp_ist": _now_ist(),
        "event_type": entry.get("event_type") or "verification",
        **entry,
    }
    try:
        with AUDIT_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return record


def _read_audit_rows(tenant_id: Optional[str] = PUBLIC_TENANT_ID) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Returns (verification_rows_newest_first, esign_map_by_audit_id) scoped to tenant_id (or all if None)."""
    verify_rows: List[Dict[str, Any]] = []
    esign_by_id: Dict[str, Dict[str, Any]] = {}
    if AUDIT_FILE.is_file():
        for line in AUDIT_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("event_type") == "esign":
                target = row.get("target_audit_id")
                if target:
                    esign_by_id[target] = row.get("e_signature") or {}
            else:
                row_tid = row.get("tenant_id") or PUBLIC_TENANT_ID
                if tenant_id is None or row_tid == tenant_id:
                    verify_rows.append(row)
    seen_ids = set()
    for r in verify_rows:
        aid = r.get("audit_id")
        if aid:
            seen_ids.add(aid)
            if aid in esign_by_id:
                r["e_signature"] = esign_by_id[aid]
    verify_rows.reverse()

    # Merge any SQLite packets (e.g. seeded plant packets) not present in JSONL
    try:
        for pkt in chase_store.list_packets(tenant_id=tenant_id, limit=50):
            if pkt["audit_id"] not in seen_ids:
                if pkt["audit_id"] in esign_by_id and not pkt.get("e_signature"):
                    pkt["e_signature"] = esign_by_id[pkt["audit_id"]]
                verify_rows.append(pkt)
    except Exception:
        pass
    verify_rows.sort(key=lambda x: str(x.get("timestamp_ist") or ""), reverse=True)
    return verify_rows, esign_by_id


def _extract_coa_from_b64(file_base64: str, filename: str, ephemeral: bool = False) -> Tuple[Dict[str, Any], str, bool]:
    raw_b64 = file_base64.split(",", 1)[-1].strip()
    try:
        blob = base64.b64decode(raw_b64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 file: {exc}") from exc

    doc_hash = hashlib.sha256(blob).hexdigest()
    short_hash = doc_hash[:16].upper()

    cache_file = CACHE_DIR / f"coa_{doc_hash[:24]}.json"
    if not ephemeral and cache_file.is_file():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8")), short_hash, True
        except Exception:
            pass

    pages: List[Image.Image] = []
    if blob[:4] == b"%PDF" or filename.lower().endswith(".pdf"):
        try:
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(blob)
            for i in range(min(len(pdf), 4)):
                pages.append(pdf[i].render(scale=200 / 72).to_pil().convert("RGB"))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not render PDF: {exc}") from exc
    else:
        try:
            pages.append(Image.open(io.BytesIO(blob)).convert("RGB"))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not decode image: {exc}") from exc

    try:
        extracted_coa = extractor.extract(pages)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not ephemeral:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(extracted_coa, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(cache_file)
        except Exception:
            pass

    return extracted_coa, short_hash, False


class UploadVerifyRequest(BaseModel):
    spec_id: str
    file_base64: str
    filename: str = "supplier_coa.pdf"
    reviewer_name: str = "QA Reviewer"
    iqc_bundle: Optional[Dict[str, Any]] = None
    ephemeral_mode: bool = False


class RecheckRequest(BaseModel):
    spec_id: str
    coa: Dict[str, Any]
    doc_sha256: str = ""
    source: str = "recheck"
    reviewer_name: str = "QA Reviewer"
    iqc_bundle: Optional[Dict[str, Any]] = None
    ephemeral_mode: bool = True


class CreateChaseRequest(BaseModel):
    audit_id: str = ""
    spec_id: str
    material_name: str
    spec_code: str = ""
    batch_no: str = ""
    supplier_name: str = ""
    supplier_email: str = ""
    supplier_whatsapp: str = ""
    due_hours: int = 48
    created_by: str = "QA Reviewer"
    notes: str = ""
    coa: Dict[str, Any] = {}
    findings: List[Dict[str, Any]] = []
    iqc_checks: List[Dict[str, Any]] = []
    email_subject: Optional[str] = None
    email_body: Optional[str] = None
    whatsapp_text: Optional[str] = None


class ChaseRemindRequest(BaseModel):
    actor: str = "QA Reviewer"
    channel: str = "email"


class ChaseStatusRequest(BaseModel):
    status: str
    actor: str = "QA Reviewer"
    notes: str = ""


class ChaseRevisedSubmitRequest(BaseModel):
    actor: str = "Supplier Portal"
    simulate_clean: bool = False
    demo_id: Optional[str] = None
    file_base64: Optional[str] = None
    filename: str = "revised_coa.pdf"
    provided_declarations: Optional[List[str]] = None
    ephemeral_mode: bool = False


class DemoBookingRequest(BaseModel):
    track: str = "coa_stress_test"
    full_name: str
    work_email: str
    company: str = ""
    phone: str = ""
    preferred_date: str = ""
    preferred_slot: str = "Afternoon (2:00 – 5:00 PM IST)"
    monthly_coas: str = ""
    notes: str = ""


class SignupRequest(BaseModel):
    company_name: str
    full_name: str
    email: str
    password: str
    role: str = "QA / IQC Head"
    plant_location: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str


class AdminLoginRequest(BaseModel):
    token: str


class SpecUpdateRequest(BaseModel):
    spec_id: str
    material_name: str
    spec_code: str = "MS-CUSTOM-001"
    category: str = "Pharma API"
    cas_number: Optional[str] = ""
    required_pharmacopeia: Optional[List[str]] = None
    min_shelf_life_pct: Optional[float] = 75.0
    required_storage_temp: Optional[str] = None
    required_declarations: Optional[List[str]] = None
    approved_by: Optional[str] = None
    params: List[Dict[str, Any]]


class SpecIngestRequest(BaseModel):
    file_base64: str
    filename: str = "raw_material_spec.pdf"


class SpecChatRequest(BaseModel):
    instruction: str
    current_spec: Optional[Dict[str, Any]] = None
    spec_id: Optional[str] = None


class ESignRequest(BaseModel):
    signer_name: str
    signer_role: str = "QA Head / Authorized Signatory"
    meaning: str = "QA Release / Disposition Approval (21 CFR Part 11)"
    pin_confirm: str
    comment: str = ""


class SupplierPrecheckRequest(BaseModel):
    spec_id: str
    supplier_name: str = ""
    po_number: str = ""
    qty_kg: Optional[float] = None
    demo_id: Optional[str] = None
    file_base64: Optional[str] = None
    filename: str = "supplier_coa.pdf"
    iqc_bundle: Optional[Dict[str, Any]] = None


app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse((BASE_DIR / "static" / "index.html").read_text(encoding="utf-8"))


@app.get("/supplier", response_class=HTMLResponse)
def supplier_portal():
    return HTMLResponse((BASE_DIR / "static" / "supplier.html").read_text(encoding="utf-8"))


@app.get("/security", response_class=HTMLResponse)
def security_page():
    return HTMLResponse((BASE_DIR / "static" / "security.html").read_text(encoding="utf-8"))


@app.get("/nda", response_class=HTMLResponse)
def nda_page():
    return HTMLResponse((BASE_DIR / "static" / "nda.html").read_text(encoding="utf-8"))


@app.get("/book", response_class=HTMLResponse)
def book_walkthrough_page():
    html_txt = (BASE_DIR / "static" / "book.html").read_text(encoding="utf-8")
    cal_url = (os.environ.get("BOOKING_CALENDAR_URL") or "").strip()
    html_txt = html_txt.replace("__CALENDAR_URL__", json.dumps(cal_url))
    return HTMLResponse(html_txt)


@app.get("/login", response_class=HTMLResponse)
@app.get("/signup", response_class=HTMLResponse)
def login_page():
    return HTMLResponse((BASE_DIR / "static" / "login.html").read_text(encoding="utf-8"))


@app.get("/admin", response_class=HTMLResponse)
def admin_portal_page():
    return HTMLResponse((BASE_DIR / "static" / "admin.html").read_text(encoding="utf-8"))


# ---------------- MULTI-TENANT CLIENT AUTHENTICATION ----------------

@app.get("/v1/auth/me")
def auth_me(request: Request):
    tid, tenant = _resolve_tenant(request)
    return {
        "authenticated": bool(tenant),
        "tenant_id": tid,
        "tenant": tenant,
        "demo_client_preview": {
            "company_name": DEMO_CLIENT_COMPANY,
            "plant_location": DEMO_CLIENT_LOCATION,
            "full_name": DEMO_CLIENT_NAME,
            "role": DEMO_CLIENT_ROLE,
            "email": DEMO_CLIENT_EMAIL,
        },
    }


@app.post("/v1/auth/signup")
def auth_signup(req: SignupRequest):
    company = (req.company_name or "").strip()
    full_name = (req.full_name or "").strip()
    email = (req.email or "").strip().lower()
    password = req.password or ""
    if len(company) < 2:
        raise HTTPException(status_code=400, detail="Please enter your plant or company name.")
    if len(full_name) < 2:
        raise HTTPException(status_code=400, detail="Please enter your full name.")
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid work email.")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")
    try:
        tenant = chase_store.create_tenant(
            company_name=company,
            full_name=full_name,
            email=email,
            password=password,
            role=req.role,
            plant_location=req.plant_location,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    token = chase_store.create_session(tenant["tenant_id"])
    resp = JSONResponse({"status": "SIGNED_UP", "tenant": tenant})
    _set_session_cookie(resp, token)
    return resp


@app.post("/v1/auth/login")
def auth_login(req: LoginRequest):
    tenant = chase_store.authenticate_tenant(req.email, req.password)
    if not tenant:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    token = chase_store.create_session(tenant["tenant_id"])
    resp = JSONResponse({"status": "LOGGED_IN", "tenant": tenant})
    _set_session_cookie(resp, token)
    return resp


@app.post("/v1/auth/demo-login")
def auth_demo_login():
    tenant = chase_store.get_tenant(DEMO_CLIENT_TENANT_ID)
    if not tenant:
        _d = DEMO_COA_CASES["paracetamol_vendor_trap"]
        _sp = DEFAULT_MASTER_SPECS[_d["spec_id"]]
        _rep = verify_coa_against_spec(_d["coa"], _sp, HISTORICAL_BATCHES.get(_d["spec_id"], []), _d.get("iqc_bundle"))
        _dc = DEMO_COA_CASES["mcc_clean_release"]
        _spc = DEFAULT_MASTER_SPECS[_dc["spec_id"]]
        _repc = verify_coa_against_spec(_dc["coa"], _spc, HISTORICAL_BATCHES.get(_dc["spec_id"], []), _dc.get("iqc_bundle"))
        chase_store.ensure_demo_client(_sp, _d["coa"], _rep, _spc, _dc["coa"], _repc)
        tenant = chase_store.get_tenant(DEMO_CLIENT_TENANT_ID)
    if not tenant:
        raise HTTPException(status_code=500, detail="Sample client workspace could not be initialized.")
    token = chase_store.create_session(tenant["tenant_id"])
    resp = JSONResponse({"status": "LOGGED_IN", "tenant": tenant})
    _set_session_cookie(resp, token)
    return resp


@app.post("/v1/auth/logout")
def auth_logout(request: Request):
    chase_store.delete_session(request.cookies.get(SESSION_COOKIE_NAME))
    resp = JSONResponse({"status": "LOGGED_OUT"})
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return resp


# ---------------- ADMIN PORTAL API ----------------

@app.post("/v1/admin/login")
def admin_login(req: AdminLoginRequest):
    expected = (os.environ.get("SPECGUARD_ADMIN_TOKEN") or "").strip()
    if not expected or (req.token or "").strip() != expected:
        raise HTTPException(status_code=401, detail="Invalid admin token.")
    resp = JSONResponse({"status": "ADMIN_AUTHENTICATED"})
    resp.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=expected,
        httponly=True,
        samesite="lax",
        max_age=24 * 3600,
        path="/",
    )
    return resp


@app.post("/v1/admin/logout")
def admin_logout():
    resp = JSONResponse({"status": "ADMIN_LOGGED_OUT"})
    resp.delete_cookie(ADMIN_COOKIE_NAME, path="/")
    return resp


@app.get("/v1/admin/overview")
def admin_overview(request: Request):
    if not _is_admin(request):
        raise HTTPException(status_code=401, detail="Admin authentication required.")
    tenants = chase_store.list_tenants()
    bookings = chase_store.list_bookings()
    packets = chase_store.list_packets(tenant_id=None, limit=100)
    all_audit, _ = _read_audit_rows(tenant_id=None)
    cached_files = len(list(CACHE_DIR.glob("coa_*.json"))) if CACHE_DIR.is_dir() else 0
    api_calls = sum(1 for r in all_audit if r.get("cached") is False)
    cache_hits = sum(1 for r in all_audit if r.get("cached") is True)
    tenant_names = {t["tenant_id"]: t["company_name"] for t in tenants}
    tenant_names[PUBLIC_TENANT_ID] = "Public Demo Sandbox"
    for p in packets:
        p["workspace_name"] = tenant_names.get(p.get("tenant_id") or PUBLIC_TENANT_ID, p.get("tenant_id"))
    return {
        "stats": {
            "total_tenants": len(tenants),
            "signup_tenants": sum(1 for t in tenants if not t.get("is_demo")),
            "total_bookings": len(bookings),
            "total_packets": len(packets),
            "cached_files": cached_files,
            "api_calls_logged": api_calls,
            "cache_hits_logged": cache_hits,
        },
        "tenants": tenants,
        "bookings": bookings,
        "packets": packets,
    }


@app.post("/v1/book")
def create_walkthrough_booking(req: DemoBookingRequest):
    name = (req.full_name or "").strip()
    email = (req.work_email or "").strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Please enter your name.")
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid work email.")
    booking = chase_store.create_booking(
        track=req.track,
        full_name=name,
        work_email=email,
        company=req.company,
        phone=req.phone,
        preferred_date=req.preferred_date,
        preferred_slot=req.preferred_slot,
        monthly_coas=req.monthly_coas,
        notes=req.notes,
    )
    return {"status": "BOOKED", "booking": booking}


@app.get("/v1/bookings")
def list_walkthrough_bookings(request: Request):
    if not _is_admin(request):
        raise HTTPException(status_code=401, detail="Admin token required.")
    return {"bookings": chase_store.list_bookings()}


@app.get("/v1/packets/{audit_id}", response_class=HTMLResponse)
def get_disposition_packet(audit_id: str, request: Request, autoprint: int = 0):
    packet = chase_store.get_packet(audit_id)
    if not packet:
        raise HTTPException(status_code=404, detail="Audit & Disposition Packet not found for this record.")
    tid, _ = _resolve_tenant(request)
    pkt_tid = packet.get("tenant_id") or PUBLIC_TENANT_ID
    if pkt_tid != PUBLIC_TENANT_ID and pkt_tid != tid and not _is_admin(request):
        raise HTTPException(status_code=403, detail="This Audit & Disposition Packet belongs to another plant workspace.")
    return HTMLResponse(render_disposition_packet_html(packet, autoprint=bool(autoprint)))


@app.get("/v1/health")
def health():
    return {"status": "ok", "version": "2.0.0", "vision_ready": extractor.is_available()}


@app.get("/v1/specs")
def list_specs(request: Request):
    tid, _ = _resolve_tenant(request)
    specs = _load_specs(tid)
    return {"specs": list(specs.values()), "tenant_id": tid}


@app.post("/v1/specs")
def upsert_spec(req: SpecUpdateRequest, request: Request):
    tid, _ = _resolve_tenant(request)
    specs = _load_specs(tid)
    existing = specs.get(req.spec_id, {})
    merged = {**existing, **{k: v for k, v in req.model_dump().items() if v is not None and k != "approved_by"}}
    merged = normalize_spec_dict(merged, fallback_id=req.spec_id)
    _save_spec(merged, tenant_id=tid)
    if req.approved_by:
        _append_audit({
            "source": "spec_studio",
            "reviewer": req.approved_by,
            "spec_id": merged["spec_id"],
            "material": merged["material_name"],
            "supplier": "Internal Master Spec (QMS)",
            "batch_no": merged["spec_code"],
            "doc_sha256": hashlib.sha256(json.dumps(merged, sort_keys=True).encode("utf-8")).hexdigest()[:16].upper(),
            "verdict": "MASTER SPEC APPROVED",
            "verdict_code": "GREEN",
            "oos": 0,
            "oot": 0,
        }, tenant_id=tid)
    return {"status": "saved", "spec": merged}


@app.post("/v1/specs/ingest")
def ingest_rms_spec(req: SpecIngestRequest):
    raw_b64 = req.file_base64.split(",", 1)[-1].strip()
    try:
        blob = base64.b64decode(raw_b64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 file: {exc}") from exc
    try:
        draft_spec = spec_builder.ingest_document(blob, req.filename)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse RMS file: {exc}") from exc
    return {
        "status": "DRAFT_READY",
        "requires_qa_approval": True,
        "filename": req.filename,
        "draft_spec": draft_spec,
    }


@app.post("/v1/specs/chat")
def chat_build_spec(req: SpecChatRequest, request: Request):
    tid, _ = _resolve_tenant(request)
    cur = req.current_spec
    if cur is None and req.spec_id:
        cur = _load_specs(tid).get(req.spec_id)
    try:
        res = spec_builder.chat_edit_spec(req.instruction, cur)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"status": "DRAFT_READY", **res}


@app.get("/v1/demos")
def list_demos():
    return {
        "demos": [
            {
                "demo_id": d["demo_id"],
                "title": d["title"],
                "subtitle": d["subtitle"],
                "spec_id": d["spec_id"],
            }
            for d in DEMO_COA_CASES.values()
        ]
    }


@app.post("/v1/verify-demo/{demo_id}")
def verify_demo(demo_id: str, request: Request, spec_id: Optional[str] = None, reviewer_name: str = "QA Reviewer"):
    tid, tenant = _resolve_tenant(request)
    demo = DEMO_COA_CASES.get(demo_id)
    if not demo:
        raise HTTPException(status_code=404, detail="Demo case not found.")
    specs = _load_specs(tid)
    eff_spec_id = spec_id or demo["spec_id"]
    spec = specs.get(eff_spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Master Spec not found.")

    eff_reviewer = reviewer_name
    if tenant and reviewer_name == "QA Reviewer":
        eff_reviewer = f"{tenant['full_name']} ({tenant['role']})"

    coa = demo["coa"]
    iqc_bundle = demo.get("iqc_bundle") or {}
    history = HISTORICAL_BATCHES.get(eff_spec_id, [])
    report = verify_coa_against_spec(coa, spec, history, iqc_bundle)
    doc_hash = hashlib.sha256(json.dumps(coa, sort_keys=True).encode("utf-8")).hexdigest()[:16].upper()
    audit_rec = _append_audit({
        "source": f"demo:{demo_id}",
        "reviewer": eff_reviewer,
        "spec_id": eff_spec_id,
        "material": coa.get("material_name"),
        "supplier": coa.get("supplier_name"),
        "batch_no": coa.get("batch_no"),
        "doc_sha256": doc_hash,
        "verdict": report["verdict"],
        "verdict_code": report["verdict_code"],
        "oos": report["counts"]["oos"],
        "oot": report["counts"]["oot"],
    }, tenant_id=tid)
    chase_store.save_packet(
        audit=audit_rec,
        coa=coa,
        spec=spec,
        report=report,
        doc_sha256=doc_hash,
        pdf_retention_mode="ephemeral_purged",
        tenant_id=tid,
    )
    erp_payload = build_erp_release_payload(coa, spec, report, audit_rec)
    return {
        "status": "COMPLETED",
        "mode": "demo",
        "doc_sha256": doc_hash,
        "audit": audit_rec,
        "spec": spec,
        "coa": coa,
        "iqc_bundle": iqc_bundle,
        "report": report,
        "erp_payload": erp_payload,
    }


@app.post("/v1/verify-upload")
def verify_upload(req: UploadVerifyRequest, request: Request):
    tid, _ = _resolve_tenant(request)
    specs = _load_specs(tid)
    spec = specs.get(req.spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Master Spec not found.")

    extracted_coa, short_hash, cached = _extract_coa_from_b64(req.file_base64, req.filename, ephemeral=req.ephemeral_mode)
    history = HISTORICAL_BATCHES.get(req.spec_id, [])
    report = verify_coa_against_spec(extracted_coa, spec, history, req.iqc_bundle)
    audit_rec = _append_audit({
        "source": req.filename,
        "reviewer": req.reviewer_name,
        "spec_id": req.spec_id,
        "material": extracted_coa.get("material_name"),
        "supplier": extracted_coa.get("supplier_name"),
        "batch_no": extracted_coa.get("batch_no"),
        "doc_sha256": short_hash,
        "verdict": report["verdict"],
        "verdict_code": report["verdict_code"],
        "oos": report["counts"]["oos"],
        "oot": report["counts"]["oot"],
        "cached": cached,
        "pdf_retention_mode": "ephemeral_purged" if req.ephemeral_mode else "cached",
    }, tenant_id=tid)
    chase_store.save_packet(
        audit=audit_rec,
        coa=extracted_coa,
        spec=spec,
        report=report,
        doc_sha256=short_hash,
        pdf_retention_mode="ephemeral_purged" if req.ephemeral_mode else "cached",
        tenant_id=tid,
    )
    erp_payload = build_erp_release_payload(extracted_coa, spec, report, audit_rec)
    return {
        "status": "COMPLETED",
        "mode": "upload",
        "cached": cached,
        "doc_sha256": short_hash,
        "audit": audit_rec,
        "spec": spec,
        "coa": extracted_coa,
        "iqc_bundle": req.iqc_bundle or {},
        "report": report,
        "erp_payload": erp_payload,
    }


@app.post("/v1/recheck")
def recheck_extracted_coa(req: RecheckRequest, request: Request):
    """Deterministically re-evaluates an already-extracted CoA with updated declarations/PO/spec — zero AI calls."""
    tid, _ = _resolve_tenant(request)
    specs = _load_specs(tid)
    spec = specs.get(req.spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Master Spec not found.")

    coa = req.coa or {}
    short_hash = (req.doc_sha256 or "").strip() or hashlib.sha256(
        json.dumps(coa, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16].upper()
    history = HISTORICAL_BATCHES.get(req.spec_id, [])
    report = verify_coa_against_spec(coa, spec, history, req.iqc_bundle)
    audit_rec = _append_audit({
        "source": req.source or "recheck",
        "reviewer": req.reviewer_name,
        "spec_id": req.spec_id,
        "material": coa.get("material_name"),
        "supplier": coa.get("supplier_name"),
        "batch_no": coa.get("batch_no"),
        "doc_sha256": short_hash,
        "verdict": report["verdict"],
        "verdict_code": report["verdict_code"],
        "oos": report["counts"]["oos"],
        "oot": report["counts"]["oot"],
        "cached": True,
        "pdf_retention_mode": "ephemeral_purged" if req.ephemeral_mode else "cached",
    }, tenant_id=tid)
    chase_store.save_packet(
        audit=audit_rec,
        coa=coa,
        spec=spec,
        report=report,
        doc_sha256=short_hash,
        pdf_retention_mode="ephemeral_purged" if req.ephemeral_mode else "cached",
        tenant_id=tid,
    )
    erp_payload = build_erp_release_payload(coa, spec, report, audit_rec)
    return {
        "status": "COMPLETED",
        "mode": "recheck",
        "cached": True,
        "doc_sha256": short_hash,
        "audit": audit_rec,
        "spec": spec,
        "coa": coa,
        "iqc_bundle": req.iqc_bundle or {},
        "report": report,
        "erp_payload": erp_payload,
    }


@app.post("/v1/audit/{audit_id}/esign")
def esign_audit_record(audit_id: str, req: ESignRequest, request: Request):
    tid, _ = _resolve_tenant(request)
    signer = (req.signer_name or "").strip()
    if len(signer) < 2:
        raise HTTPException(status_code=400, detail="Signer name is required for 21 CFR Part 11 sign-off.")
    if len((req.pin_confirm or "").strip()) < 4:
        raise HTTPException(status_code=400, detail="Enter your 4+ character QA PIN / password to attest electronic signature.")

    signed_at = _now_ist()
    sig_material = f"{audit_id}|{signer}|{req.signer_role}|{req.meaning}|{signed_at}"
    sig_hash = hashlib.sha256(sig_material.encode("utf-8")).hexdigest()[:24].upper()
    e_sig = {
        "signed_by": signer,
        "signer_role": req.signer_role,
        "meaning": req.meaning,
        "comment": (req.comment or "").strip(),
        "signed_at_ist": signed_at,
        "signature_hash": f"CFR11-{sig_hash}",
    }
    _append_audit({
        "event_type": "esign",
        "target_audit_id": audit_id,
        "e_signature": e_sig,
    }, tenant_id=tid)
    chase_store.attach_packet_esign(audit_id, e_sig)
    return {"status": "SIGNED", "audit_id": audit_id, "e_signature": e_sig}


@app.get("/v1/scorecards")
def get_supplier_scorecards(request: Request):
    tid, _ = _resolve_tenant(request)
    verify_rows, _ = _read_audit_rows(tenant_id=tid)
    seed = SEED_SUPPLIER_HISTORY if tid in (PUBLIC_TENANT_ID, DEMO_CLIENT_TENANT_ID) else []
    cards = compute_supplier_scorecards(verify_rows, seed)
    return {"scorecards": cards}


@app.post("/v1/supplier/precheck")
def supplier_precheck(req: SupplierPrecheckRequest, request: Request):
    tid, _ = _resolve_tenant(request)
    specs = _load_specs(tid)
    spec = specs.get(req.spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Buyer Master Spec not found.")

    cached = False
    bundle = dict(req.iqc_bundle or {})
    if req.demo_id:
        demo = DEMO_COA_CASES.get(req.demo_id)
        if not demo:
            raise HTTPException(status_code=404, detail="Sample CoA not found.")
        coa = json.loads(json.dumps(demo["coa"]))
        if req.supplier_name.strip():
            coa["supplier_name"] = req.supplier_name.strip()
        bundle = {**(demo.get("iqc_bundle") or {}), **bundle}
        doc_hash = hashlib.sha256(json.dumps(coa, sort_keys=True).encode("utf-8")).hexdigest()[:16].upper()
        source = f"supplier_portal:demo:{req.demo_id}"
    elif req.file_base64:
        coa, doc_hash, cached = _extract_coa_from_b64(req.file_base64, req.filename)
        if req.supplier_name.strip() and not coa.get("supplier_name"):
            coa["supplier_name"] = req.supplier_name.strip()
        source = f"supplier_portal:{req.filename}"
    else:
        raise HTTPException(status_code=400, detail="Upload a CoA file or choose a sample CoA to pre-check.")

    if req.po_number.strip():
        bundle["po_number"] = req.po_number.strip()
    if req.qty_kg is not None:
        bundle["po_qty_kg"] = req.qty_kg
        bundle.setdefault("received_qty_kg", req.qty_kg)

    history = HISTORICAL_BATCHES.get(req.spec_id, [])
    report = verify_coa_against_spec(coa, spec, history, bundle)
    oos_count = int(report["counts"]["oos"])
    cleared = oos_count == 0
    gate_status = "CLEARED_TO_SHIP" if cleared else "SHIPMENT_BLOCKED"
    gate_pass_id = f"GP-{uuid.uuid4().hex[:8].upper()}" if cleared else None

    blocking_reasons: List[str] = []
    for f in report.get("findings") or []:
        if f["status"] == "OOS":
            blocking_reasons.append(f"{f['parameter']}: {f['reason']}")
    for c in report.get("iqc_checks") or []:
        if c["status"] == "OOS":
            blocking_reasons.append(f"[{c['category']}] {c['check']}: {c['note']}")

    audit_rec = _append_audit({
        "source": source,
        "reviewer": f"Supplier Portal ({coa.get('supplier_name') or req.supplier_name or 'Vendor'})",
        "spec_id": req.spec_id,
        "material": coa.get("material_name"),
        "supplier": coa.get("supplier_name") or req.supplier_name,
        "batch_no": coa.get("batch_no"),
        "doc_sha256": doc_hash,
        "verdict": f"{gate_status} ({gate_pass_id})" if gate_pass_id else gate_status,
        "verdict_code": "GREEN" if cleared else "RED",
        "oos": oos_count,
        "oot": report["counts"]["oot"],
        "cached": cached,
    }, tenant_id=tid)
    chase_store.save_packet(
        audit=audit_rec,
        coa=coa,
        spec=spec,
        report=report,
        doc_sha256=doc_hash,
        pdf_retention_mode="ephemeral_purged",
        tenant_id=tid,
    )
    return {
        "status": "COMPLETED",
        "gate_status": gate_status,
        "gate_pass_id": gate_pass_id,
        "blocking_reasons": blocking_reasons,
        "doc_sha256": doc_hash,
        "audit": audit_rec,
        "spec": spec,
        "coa": coa,
        "report": report,
    }


@app.get("/v1/audit-log")
def get_audit_log(request: Request):
    tid, _ = _resolve_tenant(request)
    rows, _ = _read_audit_rows(tenant_id=tid)
    pkt_ids = chase_store.list_packet_ids(tenant_id=tid)
    for r in rows:
        r["has_packet"] = bool(r.get("audit_id") in pkt_ids)
    return {"entries": rows[:50], "tenant_id": tid}


# ---------------- VENDOR FOLLOW-UP (CHASE) TRACKER & MAGIC UPLOAD LOOP ----------------

@app.get("/v1/chases")
def list_vendor_chases(request: Request, status: Optional[str] = None):
    tid, _ = _resolve_tenant(request)
    return chase_store.list_chases(status_filter=status, tenant_id=tid)


@app.get("/v1/chases/{case_id}")
def get_vendor_chase(case_id: str):
    chase = chase_store.get_chase(case_id)
    if not chase:
        raise HTTPException(status_code=404, detail="Vendor chase case not found.")
    chase_tid = chase.get("tenant_id") or PUBLIC_TENANT_ID
    spec = _load_specs(chase_tid).get(chase["spec_id"])
    return {"chase": chase, "spec": spec}


@app.post("/v1/chases")
def create_vendor_chase(req: CreateChaseRequest, request: Request):
    tid, _ = _resolve_tenant(request)
    specs = _load_specs(tid)
    spec = specs.get(req.spec_id) or {"spec_id": req.spec_id, "material_name": req.material_name, "spec_code": req.spec_code}
    case_id = f"CHASE-{datetime.now(timezone.utc).strftime('%y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
    base_url = str(request.base_url).rstrip("/")
    magic_url = f"{base_url}/supplier?case={case_id}"

    coa_obj = dict(req.coa or {})
    coa_obj.setdefault("material_name", req.material_name or spec.get("material_name"))
    coa_obj.setdefault("supplier_name", req.supplier_name or "Supplier Quality Team")
    coa_obj.setdefault("batch_no", req.batch_no or "N/A")

    tpl = build_chase_templates(
        coa_obj,
        spec,
        req.findings,
        req.iqc_checks,
        supplier_portal_url=magic_url,
        due_hours=req.due_hours,
    )
    email_subject = (req.email_subject or "").strip() or tpl["subject"]
    email_body = (req.email_body or "").strip() or tpl["email_body"]
    whatsapp_text = (req.whatsapp_text or "").strip() or tpl["whatsapp_text"]
    if magic_url not in email_body:
        email_body += f"\n\nDirect upload link (no login required): {magic_url}"
    if magic_url not in whatsapp_text:
        whatsapp_text += f"\nDirect upload link (no login needed): {magic_url}"

    snapshot = {
        "findings": [f for f in (req.findings or []) if f.get("status") != "PASS"],
        "iqc_checks": [c for c in (req.iqc_checks or []) if c.get("status") != "PASS"],
    }
    chase = chase_store.create_chase(
        audit_id=req.audit_id,
        spec_id=req.spec_id,
        material_name=req.material_name or spec.get("material_name") or "Raw Material",
        spec_code=req.spec_code or spec.get("spec_code") or "",
        batch_no=req.batch_no or "N/A",
        supplier_name=req.supplier_name or "Supplier Quality Team",
        supplier_email=req.supplier_email,
        supplier_whatsapp=req.supplier_whatsapp,
        issue_summary=tpl["issue_summary"],
        initial_snapshot=snapshot,
        email_subject=email_subject,
        email_body=email_body,
        whatsapp_text=whatsapp_text,
        created_by=req.created_by,
        due_hours=req.due_hours,
        notes=req.notes,
        case_id_override=case_id,
        tenant_id=tid,
    )
    _append_audit({
        "event_type": "vendor_chase",
        "source": f"chase:{case_id}",
        "reviewer": req.created_by,
        "spec_id": req.spec_id,
        "material": chase["material_name"],
        "supplier": chase["supplier_name"],
        "batch_no": chase["batch_no"],
        "doc_sha256": req.audit_id or case_id,
        "verdict": f"VENDOR CHASE OPENED ({case_id})",
        "verdict_code": "AMBER",
        "oos": 0,
        "oot": 0,
    }, tenant_id=tid)
    return {"status": "CREATED", "case_id": case_id, "magic_url": magic_url, "chase": chase}


@app.post("/v1/chases/{case_id}/remind")
def remind_vendor_chase(case_id: str, req: ChaseRemindRequest):
    chase = chase_store.mark_reminded(case_id, actor=req.actor, channel=req.channel)
    if not chase:
        raise HTTPException(status_code=404, detail="Vendor chase case not found.")
    return {"status": "REMINDED", "chase": chase}


@app.post("/v1/chases/{case_id}/status")
def update_vendor_chase_status(case_id: str, req: ChaseStatusRequest):
    try:
        chase = chase_store.update_status(case_id, req.status, actor=req.actor, notes=req.notes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not chase:
        raise HTTPException(status_code=404, detail="Vendor chase case not found.")
    chase_tid = chase.get("tenant_id") or PUBLIC_TENANT_ID
    if req.status == "resolved":
        _append_audit({
            "event_type": "vendor_chase",
            "source": f"chase:{case_id}",
            "reviewer": req.actor,
            "spec_id": chase["spec_id"],
            "material": chase["material_name"],
            "supplier": chase["supplier_name"],
            "batch_no": chase["batch_no"],
            "doc_sha256": chase.get("revised_audit_id") or case_id,
            "verdict": f"VENDOR CHASE RESOLVED ({case_id})",
            "verdict_code": "GREEN",
            "oos": 0,
            "oot": 0,
        }, tenant_id=chase_tid)
    return {"status": "UPDATED", "chase": chase}


@app.post("/v1/chases/{case_id}/submit-revised")
def submit_revised_coa_for_chase(case_id: str, req: ChaseRevisedSubmitRequest):
    chase = chase_store.get_chase(case_id)
    if not chase:
        raise HTTPException(status_code=404, detail="Vendor chase case not found.")
    chase_tid = chase.get("tenant_id") or PUBLIC_TENANT_ID
    specs = _load_specs(chase_tid)
    spec = specs.get(chase["spec_id"])
    if not spec:
        raise HTTPException(status_code=404, detail="Buyer Master Spec not found.")

    cached = False
    bundle: Dict[str, Any] = {}
    if req.simulate_clean:
        coa, bundle = build_demo_corrected_coa(spec, chase["batch_no"], chase["supplier_name"])
        doc_hash = hashlib.sha256(json.dumps(coa, sort_keys=True).encode("utf-8")).hexdigest()[:16].upper()
        source = f"chase_revision:{case_id}:simulated_clean"
    elif req.demo_id:
        demo = DEMO_COA_CASES.get(req.demo_id)
        if not demo:
            raise HTTPException(status_code=404, detail="Sample CoA not found.")
        coa = json.loads(json.dumps(demo["coa"]))
        bundle = dict(demo.get("iqc_bundle") or {})
        doc_hash = hashlib.sha256(json.dumps(coa, sort_keys=True).encode("utf-8")).hexdigest()[:16].upper()
        source = f"chase_revision:{case_id}:demo:{req.demo_id}"
    elif req.file_base64:
        coa, doc_hash, cached = _extract_coa_from_b64(req.file_base64, req.filename, ephemeral=req.ephemeral_mode)
        if not coa.get("supplier_name"):
            coa["supplier_name"] = chase["supplier_name"]
        source = f"chase_revision:{case_id}:{req.filename}"
    else:
        raise HTTPException(status_code=400, detail="Upload a revised CoA file or choose a sample revision.")

    if req.provided_declarations is not None:
        bundle["provided_declarations"] = list(req.provided_declarations)

    history = HISTORICAL_BATCHES.get(chase["spec_id"], [])
    report = verify_coa_against_spec(coa, spec, history, bundle if bundle else None)
    cleared = int(report["counts"]["oos"]) == 0 and int(report["counts"].get("review") or 0) == 0
    gate_status = "CLEARED_TO_SHIP" if cleared else "SHIPMENT_BLOCKED"
    gate_pass_id = f"GP-{uuid.uuid4().hex[:8].upper()}" if cleared else None

    audit_rec = _append_audit({
        "source": source,
        "reviewer": req.actor or f"Vendor Revision ({chase['supplier_name']})",
        "spec_id": chase["spec_id"],
        "material": coa.get("material_name") or chase["material_name"],
        "supplier": coa.get("supplier_name") or chase["supplier_name"],
        "batch_no": coa.get("batch_no") or chase["batch_no"],
        "doc_sha256": doc_hash,
        "verdict": f"REVISED COA ({case_id}): {report['verdict']}",
        "verdict_code": report["verdict_code"],
        "oos": report["counts"]["oos"],
        "oot": report["counts"]["oot"],
        "cached": cached,
        "pdf_retention_mode": "ephemeral_purged" if req.ephemeral_mode else "cached",
    }, tenant_id=chase_tid)
    chase_store.save_packet(
        audit=audit_rec,
        coa=coa,
        spec=spec,
        report=report,
        doc_sha256=doc_hash,
        pdf_retention_mode="ephemeral_purged" if req.ephemeral_mode else "cached",
        tenant_id=chase_tid,
    )
    updated_chase = chase_store.attach_revised_verification(
        case_id=case_id,
        new_report=report,
        new_audit_id=audit_rec["audit_id"],
        actor=req.actor or f"Vendor ({chase['supplier_name']})",
    )
    return {
        "status": "REVERIFIED",
        "case_id": case_id,
        "gate_status": gate_status,
        "gate_pass_id": gate_pass_id,
        "doc_sha256": doc_hash,
        "audit": audit_rec,
        "spec": spec,
        "coa": coa,
        "report": report,
        "chase": updated_chase,
        "diff": (updated_chase or {}).get("revised_diff") or [],
    }
