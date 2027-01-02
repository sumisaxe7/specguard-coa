"""Lightweight SQLite store for SpecGuard Vendor Follow-Ups (Chases) & Revision Diffs.

Tracks every supplier query outside email/WhatsApp:
- Open chase ledger with SLA aging (hours/days open & overdue flags)
- Immutable chase_events log (created, reminded, revised_uploaded, resolved, escalated)
- Zero-login supplier magic link (/supplier?case=<case_id>)
- Automatic Before-vs-After diff when a revised CoA arrives
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from engine.auth import (
    DEMO_CLIENT_COMPANY,
    DEMO_CLIENT_EMAIL,
    DEMO_CLIENT_LOCATION,
    DEMO_CLIENT_NAME,
    DEMO_CLIENT_PASSWORD,
    DEMO_CLIENT_ROLE,
    DEMO_CLIENT_TENANT_ID,
    PUBLIC_TENANT_ID,
    generate_token,
    hash_password,
    verify_password,
)


IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _fmt_ist(dt: Optional[datetime] = None) -> str:
    return (dt or _now_utc()).astimezone(IST_TZ).strftime("%Y-%m-%d %H:%M:%S IST")


def _format_age(hours: float) -> str:
    if hours < 1.0:
        mins = max(1, int(round(hours * 60)))
        return f"{mins}m"
    if hours < 48.0:
        return f"{int(round(hours))}h"
    days = int(hours // 24)
    rem_h = int(round(hours - days * 24))
    return f"{days}d {rem_h}h" if rem_h else f"{days}d"


def compute_revision_diff(
    initial_snapshot: Dict[str, Any],
    new_report: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Builds a Before -> After comparison for every previously flagged parameter & IQC check."""
    diffs: List[Dict[str, Any]] = []
    old_findings = initial_snapshot.get("findings") or []
    old_iqc = initial_snapshot.get("iqc_checks") or []
    new_f_by_key = {f.get("key"): f for f in (new_report.get("findings") or [])}
    new_iqc_by_key = {(c.get("category"), c.get("check")): c for c in (new_report.get("iqc_checks") or [])}

    for of in old_findings:
        if of.get("status") == "PASS":
            continue
        nf = new_f_by_key.get(of.get("key"))
        if not nf:
            continue
        diffs.append({
            "kind": "parameter",
            "item": of.get("parameter") or of.get("key"),
            "before_value": of.get("coa_result") or "—",
            "before_status": of.get("status"),
            "before_vendor_spec": of.get("vendor_spec") or "—",
            "after_value": nf.get("coa_result") or "—",
            "after_status": nf.get("status"),
            "after_vendor_spec": nf.get("vendor_spec") or "—",
            "fixed": nf.get("status") == "PASS",
        })

    for oc in old_iqc:
        if oc.get("status") == "PASS":
            continue
        nc = new_iqc_by_key.get((oc.get("category"), oc.get("check")))
        if not nc:
            continue
        diffs.append({
            "kind": "document",
            "item": f"{oc.get('category')}: {oc.get('check')}",
            "before_value": oc.get("observed") or "—",
            "before_status": oc.get("status"),
            "after_value": nc.get("observed") or "—",
            "after_status": nc.get("status"),
            "fixed": nc.get("status") == "PASS",
        })

    return diffs


def build_demo_corrected_coa(
    spec: Dict[str, Any],
    batch_no: str,
    supplier_name: str,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Constructs a compliant revised CoA + IQC bundle matching `spec` for 1-click live demos."""
    today = _now_utc().astimezone(IST_TZ).date()
    mfg = (today - timedelta(days=14)).isoformat()
    exp = (today + timedelta(days=1080)).isoformat()
    coa_dt = (today - timedelta(days=1)).isoformat()

    tests: List[Dict[str, Any]] = []
    for sp in spec.get("params") or []:
        mn = sp.get("min_val")
        mx = sp.get("max_val")
        unit = sp.get("unit") or ""
        exp_txt = sp.get("expected_text")
        if mn is not None and mx is not None:
            mid = round((float(mn) + float(mx)) / 2.0, 3)
            u_str = f" {unit}" if unit and unit != "%" else unit
            v_spec = f"{mn}{u_str} – {mx}{u_str}"
            res_str = f"{mid}{u_str}"
        elif mx is not None:
            # Pick a comfortable compliant value at 55% of max limit
            val = round(float(mx) * 0.55, 3)
            u_str = f" {unit}" if unit and unit != "%" else unit
            v_spec = f"NMT {mx}{u_str}"
            res_str = f"{val}{u_str}"
        elif mn is not None:
            val = round(float(mn) + (0.25 if unit == "%" else 1.0), 3)
            u_str = f" {unit}" if unit and unit != "%" else unit
            v_spec = f"NLT {mn}{u_str}"
            res_str = f"{val}{u_str}"
        else:
            v_spec = exp_txt or "Complies"
            res_str = exp_txt or "Complies"

        tests.append({
            "parameter": sp["label"],
            "vendor_spec": v_spec,
            "result": res_str,
            "unit": unit,
            "vendor_status": "Complies",
        })

    pharms = spec.get("required_pharmacopeia") or ["USP"]
    coa = {
        "material_name": spec.get("material_name") or "Raw Material",
        "supplier_name": supplier_name or "Supplier Quality Team",
        "batch_no": f"{batch_no}-REV1" if batch_no and not batch_no.endswith("-REV1") else (batch_no or "REV-001"),
        "mfg_date": mfg,
        "exp_date": exp,
        "coa_date": coa_dt,
        "pharmacopeia_grade": " / ".join(pharms[:2]),
        "cas_number": spec.get("cas_number") or "",
        "tests": tests,
    }
    bundle = {
        "po_number": "PO-2026-REV",
        "po_qty_kg": 500,
        "received_qty_kg": 500,
        "packing_list_batch": coa["batch_no"],
        "receipt_date": today.isoformat(),
        "sds_storage_temp": spec.get("required_storage_temp") or "15°C – 25°C Dry Store",
        "sds_hazard_codes": "Per SDS",
        "provided_declarations": list(spec.get("required_declarations") or []),
    }
    return coa, bundle


class ChaseStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS vendor_chases (
                    case_id TEXT PRIMARY KEY,
                    audit_id TEXT NOT NULL,
                    spec_id TEXT NOT NULL,
                    material_name TEXT NOT NULL,
                    spec_code TEXT NOT NULL,
                    batch_no TEXT NOT NULL,
                    supplier_name TEXT NOT NULL,
                    supplier_email TEXT DEFAULT '',
                    supplier_whatsapp TEXT DEFAULT '',
                    issue_summary_json TEXT NOT NULL,
                    initial_snapshot_json TEXT NOT NULL,
                    email_subject TEXT DEFAULT '',
                    email_body TEXT DEFAULT '',
                    whatsapp_text TEXT DEFAULT '',
                    chase_status TEXT NOT NULL DEFAULT 'awaiting_vendor',
                    created_by TEXT DEFAULT 'QA Reviewer',
                    created_at_utc TEXT NOT NULL,
                    created_at_ist TEXT NOT NULL,
                    due_at_utc TEXT NOT NULL,
                    reminded_at_ist TEXT DEFAULT '',
                    reminder_count INTEGER NOT NULL DEFAULT 0,
                    resolved_at_ist TEXT DEFAULT '',
                    revised_audit_id TEXT DEFAULT '',
                    revised_verdict_code TEXT DEFAULT '',
                    revised_diff_json TEXT DEFAULT '[]',
                    notes TEXT DEFAULT ''
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chase_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    detail TEXT DEFAULT '',
                    created_at_ist TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS batch_packets (
                    audit_id TEXT PRIMARY KEY,
                    spec_id TEXT NOT NULL,
                    material_name TEXT NOT NULL,
                    spec_code TEXT DEFAULT '',
                    batch_no TEXT NOT NULL,
                    supplier_name TEXT NOT NULL,
                    doc_sha256 TEXT NOT NULL,
                    source TEXT DEFAULT '',
                    reviewer TEXT DEFAULT 'QA Reviewer',
                    verdict TEXT NOT NULL,
                    verdict_code TEXT NOT NULL,
                    pdf_retention_mode TEXT DEFAULT 'ephemeral_purged',
                    created_at_ist TEXT NOT NULL,
                    coa_json TEXT NOT NULL,
                    spec_json TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    e_signature_json TEXT DEFAULT '',
                    events_json TEXT DEFAULT '[]'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS demo_bookings (
                    booking_id TEXT PRIMARY KEY,
                    track TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    work_email TEXT NOT NULL,
                    company TEXT DEFAULT '',
                    phone TEXT DEFAULT '',
                    preferred_date TEXT DEFAULT '',
                    preferred_slot TEXT DEFAULT '',
                    monthly_coas TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    created_at_ist TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tenants (
                    tenant_id TEXT PRIMARY KEY,
                    company_name TEXT NOT NULL,
                    plant_location TEXT DEFAULT '',
                    email TEXT UNIQUE NOT NULL,
                    full_name TEXT NOT NULL,
                    role TEXT DEFAULT 'QA Head',
                    password_hash TEXT NOT NULL,
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    created_at_ist TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    expires_at_utc TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tenant_specs (
                    tenant_id TEXT NOT NULL,
                    spec_id TEXT NOT NULL,
                    spec_json TEXT NOT NULL,
                    updated_at_ist TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, spec_id)
                )
            """)
            # Lightweight in-place schema migration for existing DBs
            for tbl in ("vendor_chases", "batch_packets"):
                cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "tenant_id" not in cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN tenant_id TEXT NOT NULL DEFAULT '{PUBLIC_TENANT_ID}'")

    def seed_demo_if_empty(self, spec: Dict[str, Any], demo_coa: Dict[str, Any], demo_report: Dict[str, Any]) -> None:
        """Seeds 1 realistic aged open chase + matching AUD-DEMO-01 disposition packet on fresh or upgraded DB."""
        with self._connect() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM vendor_chases").fetchone()[0]
            created_dt = _now_utc() - timedelta(hours=26)
            due_dt = created_dt + timedelta(hours=48)
            case_id = "CHASE-DEMO-01"
            tpl = demo_report.get("chase_templates") or {}
            snapshot = {
                "findings": [f for f in (demo_report.get("findings") or []) if f.get("status") != "PASS"],
                "iqc_checks": [c for c in (demo_report.get("iqc_checks") or []) if c.get("status") != "PASS"],
            }
            if cnt == 0:
                conn.execute(
                    """
                    INSERT INTO vendor_chases (
                        case_id, audit_id, spec_id, material_name, spec_code, batch_no,
                        supplier_name, supplier_email, supplier_whatsapp,
                        issue_summary_json, initial_snapshot_json,
                        email_subject, email_body, whatsapp_text,
                        chase_status, created_by, created_at_utc, created_at_ist, due_at_utc, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        "AUD-DEMO-01",
                        spec.get("spec_id", "paracetamol_api_usp"),
                        demo_coa.get("material_name") or spec.get("material_name") or "Paracetamol API",
                        spec.get("spec_code") or "MS-API-014",
                        demo_coa.get("batch_no") or "PARA-26-132",
                        demo_coa.get("supplier_name") or "Sample Supplier Pvt. Ltd.",
                        "qa-dispatch@samplesupplier.example",
                        "+91 98200 00001",
                        json.dumps(tpl.get("issue_summary") or [], ensure_ascii=False),
                        json.dumps(snapshot, ensure_ascii=False),
                        tpl.get("subject") or "",
                        tpl.get("email_body") or "",
                        tpl.get("whatsapp_text") or "",
                        "awaiting_vendor",
                        "Sumit Saxena (QA)",
                        created_dt.isoformat(),
                        _fmt_ist(created_dt),
                        due_dt.isoformat(),
                        "Sample open chase showing SLA aging & zero-login vendor revision loop.",
                    ),
                )
                conn.execute(
                    "INSERT INTO chase_events (case_id, event_type, actor, detail, created_at_ist) VALUES (?, ?, ?, ?, ?)",
                    (case_id, "created", "Sumit Saxena (QA)", "Initial discrepancy chase logged for Batch PARA-26-132.", _fmt_ist(created_dt)),
                )
            has_demo_chase = conn.execute("SELECT 1 FROM vendor_chases WHERE case_id = ?", (case_id,)).fetchone()
            if has_demo_chase:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO batch_packets (
                        audit_id, spec_id, material_name, spec_code, batch_no, supplier_name,
                        doc_sha256, source, reviewer, verdict, verdict_code, pdf_retention_mode,
                        created_at_ist, coa_json, spec_json, report_json, e_signature_json, events_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "AUD-DEMO-01",
                        spec.get("spec_id", "paracetamol_api_usp"),
                        demo_coa.get("material_name") or spec.get("material_name") or "Paracetamol API",
                        spec.get("spec_code") or "MS-API-014",
                        demo_coa.get("batch_no") or "PARA-26-132",
                        demo_coa.get("supplier_name") or "Sample Supplier Pvt. Ltd.",
                        "DEMO-PARA-26-132",
                        "demo:paracetamol_vendor_trap",
                        "Sumit Saxena (QA)",
                        demo_report.get("verdict") or "QUARANTINE / REJECT (OOS)",
                        demo_report.get("verdict_code") or "RED",
                        "ephemeral_purged",
                        _fmt_ist(created_dt),
                        json.dumps(demo_coa, ensure_ascii=False),
                        json.dumps(spec, ensure_ascii=False),
                        json.dumps(demo_report, ensure_ascii=False),
                        "",
                        json.dumps([
                            {
                                "event_type": "verified",
                                "actor": "Sumit Saxena (QA)",
                                "detail": f"CoA parsed & deterministically verified against {spec.get('spec_code')}: {demo_report.get('verdict')}.",
                                "timestamp_ist": _fmt_ist(created_dt),
                            },
                            {
                                "event_type": "pdf_purged",
                                "actor": "SpecGuard Zero-Retention Engine",
                                "detail": "Raw source PDF purged from memory immediately after deterministic rule evaluation.",
                                "timestamp_ist": _fmt_ist(created_dt),
                            },
                        ], ensure_ascii=False),
                    ),
                )

    def _hydrate(self, row: sqlite3.Row, events: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        d = dict(row)
        now = _now_utc()
        try:
            created_dt = datetime.fromisoformat(d["created_at_utc"])
        except Exception:
            created_dt = now
        try:
            due_dt = datetime.fromisoformat(d["due_at_utc"])
        except Exception:
            due_dt = created_dt + timedelta(hours=48)

        age_hours = max(0.0, (now - created_dt).total_seconds() / 3600.0)
        is_open = d["chase_status"] not in ("resolved",)
        is_overdue = is_open and now > due_dt
        overdue_hours = max(0.0, (now - due_dt).total_seconds() / 3600.0) if is_overdue else 0.0

        d["issue_summary"] = json.loads(d.pop("issue_summary_json") or "[]")
        d["initial_snapshot"] = json.loads(d.pop("initial_snapshot_json") or "{}")
        d["revised_diff"] = json.loads(d.pop("revised_diff_json") or "[]")
        d["age_hours"] = round(age_hours, 1)
        d["is_overdue"] = is_overdue
        d["age_label"] = (
            f"Resolved"
            if not is_open
            else (f"Overdue {_format_age(overdue_hours)}" if is_overdue else f"{_format_age(age_hours)} open")
        )
        if events is not None:
            d["events"] = events
        return d

    def create_chase(
        self,
        *,
        audit_id: str,
        spec_id: str,
        material_name: str,
        spec_code: str,
        batch_no: str,
        supplier_name: str,
        supplier_email: str,
        supplier_whatsapp: str,
        issue_summary: List[str],
        initial_snapshot: Dict[str, Any],
        email_subject: str,
        email_body: str,
        whatsapp_text: str,
        created_by: str,
        due_hours: int = 48,
        notes: str = "",
        case_id_override: Optional[str] = None,
        tenant_id: str = PUBLIC_TENANT_ID,
    ) -> Dict[str, Any]:
        now = _now_utc()
        case_id = case_id_override or f"CHASE-{now.strftime('%y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
        due = now + timedelta(hours=max(4, min(720, int(due_hours or 48))))
        ist_now = _fmt_ist(now)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vendor_chases (
                    case_id, tenant_id, audit_id, spec_id, material_name, spec_code, batch_no,
                    supplier_name, supplier_email, supplier_whatsapp,
                    issue_summary_json, initial_snapshot_json,
                    email_subject, email_body, whatsapp_text,
                    chase_status, created_by, created_at_utc, created_at_ist, due_at_utc, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    tenant_id or PUBLIC_TENANT_ID,
                    audit_id or "",
                    spec_id,
                    material_name,
                    spec_code,
                    batch_no or "N/A",
                    supplier_name or "Supplier Quality Team",
                    (supplier_email or "").strip(),
                    (supplier_whatsapp or "").strip(),
                    json.dumps(issue_summary, ensure_ascii=False),
                    json.dumps(initial_snapshot, ensure_ascii=False),
                    email_subject,
                    email_body,
                    whatsapp_text,
                    "awaiting_vendor",
                    created_by or "QA Reviewer",
                    now.isoformat(),
                    ist_now,
                    due.isoformat(),
                    (notes or "").strip(),
                ),
            )
            conn.execute(
                "INSERT INTO chase_events (case_id, event_type, actor, detail, created_at_ist) VALUES (?, ?, ?, ?, ?)",
                (case_id, "created", created_by or "QA Reviewer", f"Vendor chase opened ({len(issue_summary)} flagged item(s)).", ist_now),
            )
        return self.get_chase(case_id)  # type: ignore[return-value]

    def get_chase(self, case_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM vendor_chases WHERE case_id = ?", (case_id,)).fetchone()
            if not row:
                return None
            ev_rows = conn.execute(
                "SELECT event_type, actor, detail, created_at_ist FROM chase_events WHERE case_id = ? ORDER BY id ASC",
                (case_id,),
            ).fetchall()
        return self._hydrate(row, [dict(r) for r in ev_rows])

    def list_chases(self, status_filter: Optional[str] = None, tenant_id: Optional[str] = PUBLIC_TENANT_ID) -> Dict[str, Any]:
        with self._connect() as conn:
            if tenant_id is None:
                rows = conn.execute("SELECT * FROM vendor_chases ORDER BY created_at_utc DESC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM vendor_chases WHERE tenant_id = ? ORDER BY created_at_utc DESC",
                    (tenant_id,),
                ).fetchall()
        all_items = [self._hydrate(r) for r in rows]
        summary = {
            "total": len(all_items),
            "open": sum(1 for c in all_items if c["chase_status"] in ("awaiting_vendor", "reminded", "escalated")),
            "revised": sum(1 for c in all_items if c["chase_status"] == "revised_received"),
            "overdue": sum(1 for c in all_items if c["is_overdue"]),
            "resolved": sum(1 for c in all_items if c["chase_status"] == "resolved"),
        }
        if status_filter and status_filter != "all":
            if status_filter == "open":
                filtered = [c for c in all_items if c["chase_status"] in ("awaiting_vendor", "reminded", "escalated")]
            else:
                filtered = [c for c in all_items if c["chase_status"] == status_filter]
        else:
            filtered = all_items
        # Sort open / revised first, then resolved; within open, oldest (highest age_hours) first
        order = {"revised_received": 0, "escalated": 1, "reminded": 2, "awaiting_vendor": 3, "resolved": 4}
        filtered.sort(key=lambda c: (order.get(c["chase_status"], 3), -c["age_hours"] if c["chase_status"] != "resolved" else 0))
        return {"summary": summary, "chases": filtered}

    def mark_reminded(self, case_id: str, actor: str, channel: str = "email") -> Optional[Dict[str, Any]]:
        ist_now = _fmt_ist()
        with self._connect() as conn:
            row = conn.execute("SELECT chase_status, reminder_count FROM vendor_chases WHERE case_id = ?", (case_id,)).fetchone()
            if not row:
                return None
            new_cnt = int(row["reminder_count"] or 0) + 1
            new_status = "reminded" if row["chase_status"] == "awaiting_vendor" else row["chase_status"]
            conn.execute(
                "UPDATE vendor_chases SET chase_status = ?, reminder_count = ?, reminded_at_ist = ? WHERE case_id = ?",
                (new_status, new_cnt, ist_now, case_id),
            )
            conn.execute(
                "INSERT INTO chase_events (case_id, event_type, actor, detail, created_at_ist) VALUES (?, ?, ?, ?, ?)",
                (case_id, "reminded", actor or "QA Reviewer", f"Follow-up reminder #{new_cnt} recorded via {channel}.", ist_now),
            )
        return self.get_chase(case_id)

    def update_status(self, case_id: str, new_status: str, actor: str, notes: str = "") -> Optional[Dict[str, Any]]:
        allowed = {"awaiting_vendor", "reminded", "revised_received", "resolved", "escalated"}
        if new_status not in allowed:
            raise ValueError(f"Invalid status '{new_status}'")
        ist_now = _fmt_ist()
        with self._connect() as conn:
            row = conn.execute("SELECT case_id FROM vendor_chases WHERE case_id = ?", (case_id,)).fetchone()
            if not row:
                return None
            resolved_at = ist_now if new_status == "resolved" else ""
            if notes.strip():
                conn.execute(
                    "UPDATE vendor_chases SET chase_status = ?, resolved_at_ist = CASE WHEN ? != '' THEN ? ELSE resolved_at_ist END, notes = ? WHERE case_id = ?",
                    (new_status, resolved_at, resolved_at, notes.strip(), case_id),
                )
            else:
                conn.execute(
                    "UPDATE vendor_chases SET chase_status = ?, resolved_at_ist = CASE WHEN ? != '' THEN ? ELSE resolved_at_ist END WHERE case_id = ?",
                    (new_status, resolved_at, resolved_at, case_id),
                )
            conn.execute(
                "INSERT INTO chase_events (case_id, event_type, actor, detail, created_at_ist) VALUES (?, ?, ?, ?, ?)",
                (case_id, new_status, actor or "QA Reviewer", notes.strip() or f"Status changed to {new_status}.", ist_now),
            )
        return self.get_chase(case_id)

    def attach_revised_verification(
        self,
        case_id: str,
        new_report: Dict[str, Any],
        new_audit_id: str,
        actor: str,
    ) -> Optional[Dict[str, Any]]:
        chase = self.get_chase(case_id)
        if not chase:
            return None
        diff = compute_revision_diff(chase.get("initial_snapshot") or {}, new_report)
        ist_now = _fmt_ist()
        verdict_code = new_report.get("verdict_code") or "AMBER"
        fixed_cnt = sum(1 for d in diff if d.get("fixed"))
        detail = f"Revised CoA re-verified ({new_audit_id}): {verdict_code} — {fixed_cnt}/{len(diff)} previously flagged item(s) now PASS."
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE vendor_chases
                SET chase_status = 'revised_received',
                    revised_audit_id = ?,
                    revised_verdict_code = ?,
                    revised_diff_json = ?
                WHERE case_id = ?
                """,
                (new_audit_id, verdict_code, json.dumps(diff, ensure_ascii=False), case_id),
            )
            conn.execute(
                "INSERT INTO chase_events (case_id, event_type, actor, detail, created_at_ist) VALUES (?, ?, ?, ?, ?)",
                (case_id, "revised_uploaded", actor or "Supplier Portal", detail, ist_now),
            )
        return self.get_chase(case_id)

    # ---------------- PERSISTENT BATCH AUDIT & DISPOSITION PACKETS ----------------

    def save_packet(
        self,
        *,
        audit: Dict[str, Any],
        coa: Dict[str, Any],
        spec: Dict[str, Any],
        report: Dict[str, Any],
        doc_sha256: str,
        pdf_retention_mode: str = "ephemeral_purged",
        tenant_id: str = PUBLIC_TENANT_ID,
    ) -> None:
        audit_id = str(audit.get("audit_id") or "").strip()
        if not audit_id:
            return
        ts = str(audit.get("timestamp_ist") or _fmt_ist())
        reviewer = str(audit.get("reviewer") or "QA Reviewer")
        events: List[Dict[str, Any]] = [
            {
                "event_type": "verified",
                "actor": reviewer,
                "detail": (
                    f"CoA deterministically evaluated against {spec.get('spec_code') or spec.get('spec_id')}: "
                    f"{report.get('verdict')} (OOS={report.get('counts', {}).get('oos', 0)}, "
                    f"OOT={report.get('counts', {}).get('oot', 0)}, "
                    f"Looser Specs={report.get('counts', {}).get('looser_specs', 0)})."
                ),
                "timestamp_ist": ts,
            }
        ]
        if pdf_retention_mode == "ephemeral_purged":
            events.append({
                "event_type": "pdf_purged",
                "actor": "SpecGuard Zero-Retention Engine",
                "detail": "Uploaded raw PDF purged immediately after verification (zero-retention mode).",
                "timestamp_ist": ts,
            })
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO batch_packets (
                    audit_id, tenant_id, spec_id, material_name, spec_code, batch_no, supplier_name,
                    doc_sha256, source, reviewer, verdict, verdict_code, pdf_retention_mode,
                    created_at_ist, coa_json, spec_json, report_json, e_signature_json, events_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    tenant_id or PUBLIC_TENANT_ID,
                    str(spec.get("spec_id") or audit.get("spec_id") or ""),
                    str(coa.get("material_name") or spec.get("material_name") or audit.get("material") or "Raw Material"),
                    str(spec.get("spec_code") or ""),
                    str(coa.get("batch_no") or audit.get("batch_no") or "N/A"),
                    str(coa.get("supplier_name") or audit.get("supplier") or "—"),
                    str(doc_sha256 or audit.get("doc_sha256") or "—"),
                    str(audit.get("source") or ""),
                    reviewer,
                    str(report.get("verdict") or audit.get("verdict") or ""),
                    str(report.get("verdict_code") or audit.get("verdict_code") or "AMBER"),
                    pdf_retention_mode,
                    ts,
                    json.dumps(coa, ensure_ascii=False),
                    json.dumps(spec, ensure_ascii=False),
                    json.dumps(report, ensure_ascii=False),
                    json.dumps(audit.get("e_signature"), ensure_ascii=False) if audit.get("e_signature") else "",
                    json.dumps(events, ensure_ascii=False),
                ),
            )

    def attach_packet_esign(self, audit_id: str, e_sig: Dict[str, Any]) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT events_json FROM batch_packets WHERE audit_id = ?", (audit_id,)).fetchone()
            if not row:
                return
            events = json.loads(row["events_json"] or "[]")
            events.append({
                "event_type": "e_signed",
                "actor": f"{e_sig.get('signed_by')} ({e_sig.get('signer_role')})",
                "detail": f"21 CFR Part 11 Electronic Signature applied: {e_sig.get('meaning')} · Hash {e_sig.get('signature_hash')}.",
                "timestamp_ist": str(e_sig.get("signed_at_ist") or _fmt_ist()),
            })
            conn.execute(
                "UPDATE batch_packets SET e_signature_json = ?, events_json = ? WHERE audit_id = ?",
                (json.dumps(e_sig, ensure_ascii=False), json.dumps(events, ensure_ascii=False), audit_id),
            )

    def get_packet(self, audit_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM batch_packets WHERE audit_id = ?", (audit_id,)).fetchone()
            if not row:
                return None
            pkt = dict(row)
            pkt["coa"] = json.loads(pkt.pop("coa_json") or "{}")
            pkt["spec"] = json.loads(pkt.pop("spec_json") or "{}")
            pkt["report"] = json.loads(pkt.pop("report_json") or "{}")
            pkt["e_signature"] = json.loads(pkt.pop("e_signature_json")) if pkt.get("e_signature_json") else None
            pkt["events"] = json.loads(pkt.pop("events_json") or "[]")

            # Pull any vendor chases linked by audit_id, revised_audit_id, or matching batch_no + spec_id within same tenant
            pkt_tid = pkt.get("tenant_id") or PUBLIC_TENANT_ID
            chase_rows = conn.execute(
                """
                SELECT * FROM vendor_chases
                WHERE tenant_id = ? AND (audit_id = ? OR revised_audit_id = ? OR (batch_no = ? AND spec_id = ?))
                ORDER BY created_at_utc ASC
                """,
                (pkt_tid, audit_id, audit_id, pkt["batch_no"], pkt["spec_id"]),
            ).fetchall()
            linked_chases: List[Dict[str, Any]] = []
            for cr in chase_rows:
                ev_rows = conn.execute(
                    "SELECT event_type, actor, detail, created_at_ist FROM chase_events WHERE case_id = ? ORDER BY id ASC",
                    (cr["case_id"],),
                ).fetchall()
                linked_chases.append(self._hydrate(cr, [dict(er) for er in ev_rows]))
            pkt["linked_chases"] = linked_chases
            return pkt

    def list_packet_ids(self, tenant_id: Optional[str] = None) -> set[str]:
        with self._connect() as conn:
            if tenant_id is None:
                rows = conn.execute("SELECT audit_id FROM batch_packets").fetchall()
            else:
                rows = conn.execute("SELECT audit_id FROM batch_packets WHERE tenant_id = ?", (tenant_id,)).fetchall()
        return {str(r[0]) for r in rows}

    def list_packets(self, tenant_id: Optional[str] = None, limit: int = 80) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if tenant_id is None:
                rows = conn.execute(
                    """
                    SELECT audit_id, tenant_id, spec_id, material_name, spec_code, batch_no, supplier_name,
                           doc_sha256, source, reviewer, verdict, verdict_code, pdf_retention_mode,
                           created_at_ist, report_json, e_signature_json
                    FROM batch_packets
                    ORDER BY created_at_ist DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT audit_id, tenant_id, spec_id, material_name, spec_code, batch_no, supplier_name,
                           doc_sha256, source, reviewer, verdict, verdict_code, pdf_retention_mode,
                           created_at_ist, report_json, e_signature_json
                    FROM batch_packets
                    WHERE tenant_id = ?
                    ORDER BY created_at_ist DESC
                    LIMIT ?
                    """,
                    (tenant_id, int(limit)),
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            rep = json.loads(d.pop("report_json") or "{}")
            cnts = rep.get("counts") or {}
            esig = json.loads(d.pop("e_signature_json")) if d.get("e_signature_json") else None
            out.append({
                "audit_id": d["audit_id"],
                "tenant_id": d["tenant_id"],
                "timestamp_ist": d["created_at_ist"],
                "source": d["source"],
                "reviewer": d["reviewer"],
                "spec_id": d["spec_id"],
                "material": d["material_name"],
                "supplier": d["supplier_name"],
                "batch_no": d["batch_no"],
                "doc_sha256": d["doc_sha256"],
                "verdict": d["verdict"],
                "verdict_code": d["verdict_code"],
                "oos": cnts.get("oos", 0),
                "oot": cnts.get("oot", 0),
                "pdf_retention_mode": d["pdf_retention_mode"],
                "e_signature": esig,
                "has_packet": True,
            })
        return out

    # ---------------- MULTI-TENANT CLIENT WORKSPACES & SESSIONS ----------------

    @staticmethod
    def _safe_tenant(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "tenant_id": row["tenant_id"],
            "company_name": row["company_name"],
            "plant_location": row["plant_location"] or "",
            "email": row["email"],
            "full_name": row["full_name"],
            "role": row["role"] or "QA Head",
            "is_demo": bool(row["is_demo"]),
            "created_at_ist": row["created_at_ist"],
        }

    def ensure_demo_client(
        self,
        spec: Dict[str, Any],
        demo_coa: Dict[str, Any],
        demo_report: Dict[str, Any],
        clean_spec: Optional[Dict[str, Any]] = None,
        clean_coa: Optional[Dict[str, Any]] = None,
        clean_report: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Seeds the pre-populated Sample Enterprise Client workspace (Taloja Formulations Pvt. Ltd.)."""
        ist_now = _fmt_ist()
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM tenants WHERE tenant_id = ?", (DEMO_CLIENT_TENANT_ID,)).fetchone()
            if not exists:
                conn.execute(
                    """
                    INSERT INTO tenants (
                        tenant_id, company_name, plant_location, email, full_name, role,
                        password_hash, is_demo, created_at_ist
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        DEMO_CLIENT_TENANT_ID,
                        DEMO_CLIENT_COMPANY,
                        DEMO_CLIENT_LOCATION,
                        DEMO_CLIENT_EMAIL.lower(),
                        DEMO_CLIENT_NAME,
                        DEMO_CLIENT_ROLE,
                        hash_password(DEMO_CLIENT_PASSWORD),
                        ist_now,
                    ),
                )

            # Seed 1 private customized Master Spec exclusively inside the sample client workspace
            custom_spec = json.loads(json.dumps(spec))
            custom_spec["spec_id"] = "tfpl_paracetamol_strict"
            custom_spec["material_name"] = "Paracetamol API — Plant 2 Strict Export Spec"
            custom_spec["spec_code"] = "MS-TFPL-014 (Plant 2 Strict)"
            custom_spec["approved_by"] = f"{DEMO_CLIENT_NAME}, {DEMO_CLIENT_COMPANY}"
            conn.execute(
                """
                INSERT OR IGNORE INTO tenant_specs (tenant_id, spec_id, spec_json, updated_at_ist)
                VALUES (?, ?, ?, ?)
                """,
                (DEMO_CLIENT_TENANT_ID, custom_spec["spec_id"], json.dumps(custom_spec, ensure_ascii=False), ist_now),
            )

            # Seed 1 private open vendor chase + 2 saved disposition packets (1 RED held + 1 GREEN released)
            has_chase = conn.execute("SELECT 1 FROM vendor_chases WHERE case_id = 'CHASE-TFPL-01'").fetchone()
            created_dt = _now_utc() - timedelta(hours=18)
            due_dt = created_dt + timedelta(hours=48)
            if not has_chase:
                tpl = demo_report.get("chase_templates") or {}
                snapshot = {
                    "findings": [f for f in (demo_report.get("findings") or []) if f.get("status") != "PASS"],
                    "iqc_checks": [c for c in (demo_report.get("iqc_checks") or []) if c.get("status") != "PASS"],
                }
                conn.execute(
                    """
                    INSERT INTO vendor_chases (
                        case_id, tenant_id, audit_id, spec_id, material_name, spec_code, batch_no,
                        supplier_name, supplier_email, supplier_whatsapp,
                        issue_summary_json, initial_snapshot_json,
                        email_subject, email_body, whatsapp_text,
                        chase_status, created_by, created_at_utc, created_at_ist, due_at_utc, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "CHASE-TFPL-01",
                        DEMO_CLIENT_TENANT_ID,
                        "AUD-TFPL-01",
                        spec.get("spec_id", "paracetamol_api_usp"),
                        demo_coa.get("material_name") or "Paracetamol API",
                        "MS-TFPL-014 (Plant 2 Strict)",
                        demo_coa.get("batch_no") or "PARA-26-132",
                        demo_coa.get("supplier_name") or "Deccan Organics Pvt. Ltd.",
                        "qa-dispatch@deccanorganics.example",
                        "+91 98200 11223",
                        json.dumps(tpl.get("issue_summary") or [], ensure_ascii=False),
                        json.dumps(snapshot, ensure_ascii=False),
                        tpl.get("subject") or "",
                        tpl.get("email_body") or "",
                        tpl.get("whatsapp_text") or "",
                        "awaiting_vendor",
                        f"{DEMO_CLIENT_NAME} ({DEMO_CLIENT_ROLE})",
                        created_dt.isoformat(),
                        _fmt_ist(created_dt),
                        due_dt.isoformat(),
                        "Plant 2 incoming dock quarantine — awaiting corrected CoA & ICH Q3D declaration.",
                    ),
                )
                conn.execute(
                    "INSERT INTO chase_events (case_id, event_type, actor, detail, created_at_ist) VALUES (?, ?, ?, ?, ?)",
                    (
                        "CHASE-TFPL-01",
                        "created",
                        f"{DEMO_CLIENT_NAME} ({DEMO_CLIENT_ROLE})",
                        "Quarantined Batch PARA-26-132 on Plant 2 GRN dock — vendor chase dispatched.",
                        _fmt_ist(created_dt),
                    ),
                )

            conn.execute(
                """
                INSERT OR IGNORE INTO batch_packets (
                    audit_id, tenant_id, spec_id, material_name, spec_code, batch_no, supplier_name,
                    doc_sha256, source, reviewer, verdict, verdict_code, pdf_retention_mode,
                    created_at_ist, coa_json, spec_json, report_json, e_signature_json, events_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "AUD-TFPL-01",
                    DEMO_CLIENT_TENANT_ID,
                    spec.get("spec_id", "paracetamol_api_usp"),
                    demo_coa.get("material_name") or "Paracetamol API",
                    "MS-TFPL-014 (Plant 2 Strict)",
                    demo_coa.get("batch_no") or "PARA-26-132",
                    demo_coa.get("supplier_name") or "Deccan Organics Pvt. Ltd.",
                    "TFPL-SHA-26132A",
                    "GRN-4418_Deccan_Paracetamol_CoA.pdf",
                    f"{DEMO_CLIENT_NAME} ({DEMO_CLIENT_ROLE})",
                    demo_report.get("verdict") or "QUARANTINE / REJECT (OOS)",
                    demo_report.get("verdict_code") or "RED",
                    "ephemeral_purged",
                    _fmt_ist(created_dt),
                    json.dumps(demo_coa, ensure_ascii=False),
                    json.dumps(spec, ensure_ascii=False),
                    json.dumps(demo_report, ensure_ascii=False),
                    "",
                    json.dumps([
                        {
                            "event_type": "verified",
                            "actor": f"{DEMO_CLIENT_NAME} ({DEMO_CLIENT_ROLE})",
                            "detail": f"CoA verified against MS-TFPL-014: {demo_report.get('verdict')}.",
                            "timestamp_ist": _fmt_ist(created_dt),
                        },
                        {
                            "event_type": "pdf_purged",
                            "actor": "SpecGuard Zero-Retention Engine",
                            "detail": "Source PDF purged immediately after verification.",
                            "timestamp_ist": _fmt_ist(created_dt),
                        },
                    ], ensure_ascii=False),
                ),
            )

            if clean_spec and clean_coa and clean_report:
                rel_dt = _now_utc() - timedelta(hours=6)
                rel_esig = {
                    "signed_by": DEMO_CLIENT_NAME,
                    "signer_role": DEMO_CLIENT_ROLE,
                    "meaning": "QA Release Approval (21 CFR Part 11)",
                    "signed_at_ist": _fmt_ist(rel_dt),
                    "signature_hash": "CFR11-TFPL9982A1C0",
                    "comment": "All parameters & ICH declarations verified; released to Plant 2 Dispensing.",
                }
                conn.execute(
                    """
                    INSERT OR IGNORE INTO batch_packets (
                        audit_id, tenant_id, spec_id, material_name, spec_code, batch_no, supplier_name,
                        doc_sha256, source, reviewer, verdict, verdict_code, pdf_retention_mode,
                        created_at_ist, coa_json, spec_json, report_json, e_signature_json, events_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "AUD-TFPL-02",
                        DEMO_CLIENT_TENANT_ID,
                        clean_spec.get("spec_id", "mcc_ph102_excipient"),
                        clean_coa.get("material_name") or "Microcrystalline Cellulose PH-102",
                        clean_spec.get("spec_code") or "MS-EXC-029",
                        clean_coa.get("batch_no") or "MCC-26-884",
                        clean_coa.get("supplier_name") or "Gujarat Excipients Ltd.",
                        "TFPL-SHA-88400B",
                        "GRN-4421_GujaratExc_MCC102_CoA.pdf",
                        f"{DEMO_CLIENT_NAME} ({DEMO_CLIENT_ROLE})",
                        clean_report.get("verdict") or "APPROVED FOR RELEASE",
                        clean_report.get("verdict_code") or "GREEN",
                        "ephemeral_purged",
                        _fmt_ist(rel_dt),
                        json.dumps(clean_coa, ensure_ascii=False),
                        json.dumps(clean_spec, ensure_ascii=False),
                        json.dumps(clean_report, ensure_ascii=False),
                        json.dumps(rel_esig, ensure_ascii=False),
                        json.dumps([
                            {
                                "event_type": "verified",
                                "actor": f"{DEMO_CLIENT_NAME} ({DEMO_CLIENT_ROLE})",
                                "detail": f"CoA verified against {clean_spec.get('spec_code')}: APPROVED FOR RELEASE.",
                                "timestamp_ist": _fmt_ist(rel_dt),
                            },
                            {
                                "event_type": "e_signed",
                                "actor": f"{DEMO_CLIENT_NAME} ({DEMO_CLIENT_ROLE})",
                                "detail": "21 CFR Part 11 Electronic Signature applied: QA Release Approval · Hash CFR11-TFPL9982A1C0.",
                                "timestamp_ist": _fmt_ist(rel_dt),
                            },
                        ], ensure_ascii=False),
                    ),
                )

    def create_tenant(
        self,
        *,
        company_name: str,
        full_name: str,
        email: str,
        password: str,
        role: str = "QA / IQC Head",
        plant_location: str = "",
    ) -> Dict[str, Any]:
        norm_email = email.strip().lower()
        tenant_id = f"ten_{uuid.uuid4().hex[:10]}"
        ist_now = _fmt_ist()
        with self._connect() as conn:
            dup = conn.execute("SELECT 1 FROM tenants WHERE email = ?", (norm_email,)).fetchone()
            if dup:
                raise ValueError("An account with this work email already exists. Please sign in instead.")
            conn.execute(
                """
                INSERT INTO tenants (
                    tenant_id, company_name, plant_location, email, full_name, role,
                    password_hash, is_demo, created_at_ist
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    tenant_id,
                    company_name.strip(),
                    plant_location.strip(),
                    norm_email,
                    full_name.strip(),
                    (role or "QA / IQC Head").strip(),
                    hash_password(password),
                    ist_now,
                ),
            )
            row = conn.execute("SELECT * FROM tenants WHERE tenant_id = ?", (tenant_id,)).fetchone()
        return self._safe_tenant(row)

    def authenticate_tenant(self, email: str, password: str) -> Optional[Dict[str, Any]]:
        norm_email = (email or "").strip().lower()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tenants WHERE email = ?", (norm_email,)).fetchone()
        if not row or not verify_password(password or "", row["password_hash"]):
            return None
        return self._safe_tenant(row)

    def get_tenant(self, tenant_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tenants WHERE tenant_id = ?", (tenant_id,)).fetchone()
        return self._safe_tenant(row) if row else None

    def create_session(self, tenant_id: str, ttl_hours: int = 168) -> str:
        token = generate_token()
        now = _now_utc()
        exp = now + timedelta(hours=ttl_hours)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO sessions (token, tenant_id, created_at_utc, expires_at_utc) VALUES (?, ?, ?, ?)",
                (token, tenant_id, now.isoformat(), exp.isoformat()),
            )
        return token

    def get_session_tenant(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        with self._connect() as conn:
            srow = conn.execute("SELECT tenant_id, expires_at_utc FROM sessions WHERE token = ?", (token,)).fetchone()
            if not srow:
                return None
            try:
                if _now_utc() > datetime.fromisoformat(srow["expires_at_utc"]):
                    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                    return None
            except Exception:
                pass
            trow = conn.execute("SELECT * FROM tenants WHERE tenant_id = ?", (srow["tenant_id"],)).fetchone()
        return self._safe_tenant(trow) if trow else None

    def delete_session(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    def list_tenants(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM tenants ORDER BY is_demo DESC, created_at_ist DESC").fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                t = self._safe_tenant(r)
                tid = t["tenant_id"]
                t["packet_count"] = conn.execute("SELECT COUNT(*) FROM batch_packets WHERE tenant_id = ?", (tid,)).fetchone()[0]
                t["chase_count"] = conn.execute("SELECT COUNT(*) FROM vendor_chases WHERE tenant_id = ?", (tid,)).fetchone()[0]
                t["custom_spec_count"] = conn.execute("SELECT COUNT(*) FROM tenant_specs WHERE tenant_id = ?", (tid,)).fetchone()[0]
                out.append(t)
        return out

    def load_tenant_specs(self, tenant_id: str) -> Dict[str, Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT spec_id, spec_json FROM tenant_specs WHERE tenant_id = ?", (tenant_id,)).fetchall()
        specs: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            try:
                specs[r["spec_id"]] = json.loads(r["spec_json"])
            except Exception:
                pass
        return specs

    def save_tenant_spec(self, tenant_id: str, spec: Dict[str, Any]) -> None:
        ist_now = _fmt_ist()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tenant_specs (tenant_id, spec_id, spec_json, updated_at_ist)
                VALUES (?, ?, ?, ?)
                """,
                (tenant_id, spec["spec_id"], json.dumps(spec, ensure_ascii=False), ist_now),
            )

    # ---------------- WALKTHROUGH / DEMO BOOKINGS ----------------

    def create_booking(
        self,
        *,
        track: str,
        full_name: str,
        work_email: str,
        company: str = "",
        phone: str = "",
        preferred_date: str = "",
        preferred_slot: str = "",
        monthly_coas: str = "",
        notes: str = "",
    ) -> Dict[str, Any]:
        now = _now_utc()
        booking_id = f"BOOK-{now.strftime('%y%m%d')}-{uuid.uuid4().hex[:4].upper()}"
        ist_now = _fmt_ist(now)
        rec = {
            "booking_id": booking_id,
            "track": (track or "coa_stress_test").strip(),
            "full_name": full_name.strip(),
            "work_email": work_email.strip(),
            "company": company.strip(),
            "phone": phone.strip(),
            "preferred_date": preferred_date.strip(),
            "preferred_slot": preferred_slot.strip(),
            "monthly_coas": monthly_coas.strip(),
            "notes": notes.strip(),
            "created_at_ist": ist_now,
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO demo_bookings (
                    booking_id, track, full_name, work_email, company, phone,
                    preferred_date, preferred_slot, monthly_coas, notes, created_at_ist
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["booking_id"], rec["track"], rec["full_name"], rec["work_email"],
                    rec["company"], rec["phone"], rec["preferred_date"], rec["preferred_slot"],
                    rec["monthly_coas"], rec["notes"], rec["created_at_ist"],
                ),
            )
        return rec

    def list_bookings(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM demo_bookings ORDER BY created_at_ist DESC").fetchall()
        return [dict(r) for r in rows]

