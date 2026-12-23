"""SpecGuard AI — Pharma & Chemical Supplier CoA QA Workbench (FastAPI Backend)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from PIL import Image

from engine.extractor import CoAExtractor
from engine.samples import DEMO_COA_CASES, HISTORICAL_BATCHES
from engine.verifier import DEFAULT_MASTER_SPECS, verify_coa_against_spec


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = DATA_DIR / "cache"
SPECS_FILE = DATA_DIR / "master_specs.json"
AUDIT_FILE = DATA_DIR / "audit_log.jsonl"
IST_TZ = timezone(timedelta(hours=5, minutes=30))

app = FastAPI(
    title="SpecGuard AI — Supplier CoA QA Workbench",
    description="Automated Supplier CoA extraction, internal Master Spec OOS/OOT verification, and ALCOA+ QA release sheets for Pharma & Chemical plants.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

extractor = CoAExtractor()


def _now_ist() -> str:
    return datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M:%S IST")


def _load_specs() -> Dict[str, Dict[str, Any]]:
    specs = json.loads(json.dumps(DEFAULT_MASTER_SPECS))
    if SPECS_FILE.is_file():
        try:
            custom = json.loads(SPECS_FILE.read_text(encoding="utf-8"))
            if isinstance(custom, dict):
                specs.update(custom)
        except Exception:
            pass
    return specs


def _save_spec(spec: Dict[str, Any]) -> None:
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


def _append_audit(entry: Dict[str, Any]) -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "audit_id": f"AUD-{uuid.uuid4().hex[:8].upper()}",
        "timestamp_ist": _now_ist(),
        **entry,
    }
    try:
        with AUDIT_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return record


class UploadVerifyRequest(BaseModel):
    spec_id: str
    file_base64: str
    filename: str = "supplier_coa.pdf"
    reviewer_name: str = "QA Reviewer"


class SpecUpdateRequest(BaseModel):
    spec_id: str
    material_name: str
    spec_code: str = "MS-CUSTOM-001"
    category: str = "Pharma API"
    params: List[Dict[str, Any]]


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse((BASE_DIR / "static" / "index.html").read_text(encoding="utf-8"))


@app.get("/v1/health")
def health():
    return {"status": "ok", "gemini_available": extractor.is_available(), "model": extractor.model_name}


@app.get("/v1/specs")
def list_specs():
    specs = _load_specs()
    return {"specs": list(specs.values())}


@app.post("/v1/specs")
def upsert_spec(req: SpecUpdateRequest):
    spec_dict = req.model_dump()
    _save_spec(spec_dict)
    return {"status": "saved", "spec": spec_dict}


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
def verify_demo(demo_id: str, spec_id: Optional[str] = None, reviewer_name: str = "QA Reviewer"):
    demo = DEMO_COA_CASES.get(demo_id)
    if not demo:
        raise HTTPException(status_code=404, detail="Demo case not found.")
    specs = _load_specs()
    eff_spec_id = spec_id or demo["spec_id"]
    spec = specs.get(eff_spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Master Spec not found.")

    coa = demo["coa"]
    history = HISTORICAL_BATCHES.get(eff_spec_id, [])
    report = verify_coa_against_spec(coa, spec, history)
    doc_hash = hashlib.sha256(json.dumps(coa, sort_keys=True).encode("utf-8")).hexdigest()[:16].upper()
    audit_rec = _append_audit({
        "source": f"demo:{demo_id}",
        "reviewer": reviewer_name,
        "spec_id": eff_spec_id,
        "material": coa.get("material_name"),
        "supplier": coa.get("supplier_name"),
        "batch_no": coa.get("batch_no"),
        "doc_sha256": doc_hash,
        "verdict": report["verdict"],
        "verdict_code": report["verdict_code"],
        "oos": report["counts"]["oos"],
        "oot": report["counts"]["oot"],
    })
    return {
        "status": "COMPLETED",
        "mode": "demo",
        "doc_sha256": doc_hash,
        "audit": audit_rec,
        "spec": spec,
        "coa": coa,
        "report": report,
    }


@app.post("/v1/verify-upload")
def verify_upload(req: UploadVerifyRequest):
    specs = _load_specs()
    spec = specs.get(req.spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Master Spec not found.")

    raw_b64 = req.file_base64.split(",", 1)[-1].strip()
    try:
        blob = base64.b64decode(raw_b64)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 file: {exc}") from exc

    doc_hash = hashlib.sha256(blob).hexdigest()
    short_hash = doc_hash[:16].upper()

    # Check SHA-256 extraction cache
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"coa_{doc_hash[:24]}.json"
    extracted_coa: Optional[Dict[str, Any]] = None
    cached = False

    if cache_file.is_file():
        try:
            extracted_coa = json.loads(cache_file.read_text(encoding="utf-8"))
            cached = True
        except Exception:
            extracted_coa = None

    if extracted_coa is None:
        pages: List[Image.Image] = []
        if blob[:4] == b"%PDF" or req.filename.lower().endswith(".pdf"):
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

        try:
            tmp = cache_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(extracted_coa, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(cache_file)
        except Exception:
            pass

    history = HISTORICAL_BATCHES.get(req.spec_id, [])
    report = verify_coa_against_spec(extracted_coa, spec, history)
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
    })

    return {
        "status": "COMPLETED",
        "mode": "upload",
        "cached": cached,
        "doc_sha256": short_hash,
        "audit": audit_rec,
        "spec": spec,
        "coa": extracted_coa,
        "report": report,
    }


@app.get("/v1/audit-log")
def get_audit_log():
    rows: List[Dict[str, Any]] = []
    if AUDIT_FILE.is_file():
        for line in AUDIT_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    rows.reverse()
    return {"entries": rows[:50]}

