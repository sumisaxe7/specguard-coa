"""One-Click A4 Batch Audit & Disposition Packet HTML renderer (print/PDF-ready)."""

from __future__ import annotations

import hashlib
import html
import json
from typing import Any, Dict, List


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def _status_color(status: str) -> str:
    st = str(status or "").upper()
    if st in ("PASS", "GREEN", "RESOLVED"):
        return "#15803d"
    if st in ("OOS", "RED", "OVERDUE"):
        return "#b91c1c"
    return "#b45309"


def render_disposition_packet_html(packet: Dict[str, Any], autoprint: bool = False) -> str:
    """Render a self-contained, A4 print/PDF-ready Incoming Material Audit & Disposition Packet."""
    coa = packet.get("coa") or {}
    spec = packet.get("spec") or {}
    report = packet.get("report") or {}
    esig = packet.get("e_signature")
    chases = packet.get("linked_chases") or []

    verdict_code = str(packet.get("verdict_code") or report.get("verdict_code") or "AMBER").upper()
    is_pass = verdict_code == "GREEN"
    is_red = verdict_code == "RED"
    v_border = "#15803d" if is_pass else ("#b91c1c" if is_red else "#b45309")
    v_bg = "#f0fdf4" if is_pass else ("#fef2f2" if is_red else "#fffbeb")
    v_fg = "#166534" if is_pass else ("#991b1b" if is_red else "#92400e")

    # Deterministic packet integrity hash (covers findings, chases, and e-signature)
    digest_input = {
        "audit_id": packet.get("audit_id"),
        "doc_sha256": packet.get("doc_sha256"),
        "verdict": packet.get("verdict"),
        "findings": report.get("findings") or [],
        "iqc_checks": report.get("iqc_checks") or [],
        "e_signature": esig,
        "chase_ids": [c.get("case_id") for c in chases],
    }
    packet_sha = hashlib.sha256(json.dumps(digest_input, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:24].upper()

    retention_mode = str(packet.get("pdf_retention_mode") or "ephemeral_purged")
    retention_label = (
        "Ephemeral Zero-Retention (Raw PDF Purged Immediately)"
        if retention_mode == "ephemeral_purged"
        else "Standard Session Cache (Zero Model Training)"
    )

    # Section 1: Parameter Verification Table
    param_rows = []
    for f in (report.get("findings") or []):
        st = str(f.get("status") or "")
        badge_txt = "LOOSER SPEC" if (st == "REVIEW" and f.get("looser_vendor_spec")) else st
        param_rows.append(
            f"<tr>"
            f"<td><strong>{_esc(f.get('parameter'))}</strong></td>"
            f"<td>{_esc(f.get('internal_spec'))}</td>"
            f"<td>{_esc(f.get('vendor_spec') or '—')}</td>"
            f"<td><strong>{_esc(f.get('coa_result'))}</strong></td>"
            f"<td style='text-align:center;font-weight:700;color:{_status_color(st)};'>{_esc(badge_txt)}</td>"
            f"<td style='font-size:10.5px;'>{_esc(f.get('reason'))}</td>"
            f"</tr>"
        )

    # Section 2: Multi-Doc IQC Bundle
    iqc_checks = report.get("iqc_checks") or []
    iqc_html = ""
    if iqc_checks:
        iqc_rows = "".join(
            f"<tr>"
            f"<td><strong>{_esc(c.get('category'))}</strong></td>"
            f"<td>{_esc(c.get('check'))}</td>"
            f"<td>{_esc(c.get('expected'))}</td>"
            f"<td>{_esc(c.get('observed'))}</td>"
            f"<td style='text-align:center;font-weight:700;color:{_status_color(c.get('status'))};'>{_esc(c.get('status'))}</td>"
            f"</tr>"
            for c in iqc_checks
        )
        iqc_html = f"""
        <h3>2. Multi-Document IQC Bundle Verification</h3>
        <table>
          <thead><tr><th>Category</th><th>Check</th><th>Requirement</th><th>Observed</th><th style="width:74px;">Status</th></tr></thead>
          <tbody>{iqc_rows}</tbody>
        </table>"""

    # Section 3: Vendor Follow-Ups & Before -> After Revision Diffs
    chases_html = ""
    if chases:
        blocks = []
        for c in chases:
            diffs = c.get("revised_diff") or []
            diff_html = ""
            if diffs:
                d_rows = "".join(
                    f"<tr>"
                    f"<td><strong>{_esc(d.get('item'))}</strong></td>"
                    f"<td><code>{_esc(d.get('before_value'))}</code> (<span style='color:{_status_color(d.get('before_status'))};font-weight:700;'>{_esc(d.get('before_status'))}</span>)</td>"
                    f"<td><code>{_esc(d.get('after_value'))}</code> (<span style='color:{_status_color(d.get('after_status'))};font-weight:700;'>{_esc(d.get('after_status'))}</span>)</td>"
                    f"</tr>"
                    for d in diffs
                )
                diff_html = f"""
                <table style="margin-top:6px;">
                  <thead><tr><th>Flagged Item</th><th>Before (Initial CoA)</th><th>After (Revised CoA {_esc(c.get('revised_audit_id') or '')})</th></tr></thead>
                  <tbody>{d_rows}</tbody>
                </table>"""
            blocks.append(
                f"<div class='chase-box'>"
                f"<div><strong>Case {_esc(c.get('case_id'))}</strong> &middot; Status: "
                f"<strong style='color:{_status_color(c.get('chase_status'))};'>{_esc(str(c.get('chase_status') or '').upper())}</strong> "
                f"({_esc(c.get('age_label'))}) &middot; Reminders sent: {_esc(c.get('reminder_count', 0))}"
                f"{' &middot; Closed: ' + _esc(c.get('resolved_at_ist')) if c.get('resolved_at_ist') else ''}</div>"
                f"{diff_html}"
                f"</div>"
            )
        chases_html = f"<h3>3. Vendor Follow-Up (Chase) &amp; Revision Reconciliation</h3>{''.join(blocks)}"

    # Section 4: Chronological ALCOA+ Event Timeline
    timeline: List[Dict[str, str]] = []
    for ev in (packet.get("events") or []):
        timeline.append({
            "ts": str(ev.get("timestamp_ist") or ""),
            "type": str(ev.get("event_type") or "event").upper(),
            "actor": str(ev.get("actor") or "System"),
            "detail": str(ev.get("detail") or ""),
        })
    for c in chases:
        for ce in (c.get("events") or []):
            timeline.append({
                "ts": str(ce.get("created_at_ist") or ""),
                "type": f"CHASE:{str(ce.get('event_type') or '').upper()}",
                "actor": str(ce.get("actor") or "QA"),
                "detail": f"[{c.get('case_id')}] {ce.get('detail') or ''}",
            })
    timeline.sort(key=lambda x: x["ts"])
    tl_rows = "".join(
        f"<tr><td style='white-space:nowrap;'>{_esc(t['ts'])}</td>"
        f"<td><code>{_esc(t['type'])}</code></td>"
        f"<td>{_esc(t['actor'])}</td>"
        f"<td>{_esc(t['detail'])}</td></tr>"
        for t in timeline
    ) or "<tr><td colspan='4'>No timeline events recorded.</td></tr>"

    # Section 5: 21 CFR Part 11 E-Sign Block
    if esig and esig.get("signature_hash"):
        esig_html = f"""
        <div class="esig-ok">
          <strong>21 CFR Part 11 Electronic Signature Verified</strong><br/>
          Signed by: <strong>{_esc(esig.get('signed_by'))}</strong> ({_esc(esig.get('signer_role'))}) &middot;
          Timestamp: {_esc(esig.get('signed_at_ist'))}<br/>
          Meaning: {_esc(esig.get('meaning'))}
          {('<br/>Comment: ' + _esc(esig.get('comment'))) if esig.get('comment') else ''}<br/>
          Cryptographic Attestation Hash: <code>{_esc(esig.get('signature_hash'))}</code>
        </div>"""
    else:
        esig_html = f"""
        <div class="sig-row">
          <div class="sig-box"><div style="height:34px;"></div><strong>QA Reviewer:</strong> {_esc(packet.get('reviewer') or '__________________')}</div>
          <div class="sig-box"><div style="height:34px;"></div><strong>QA Head / Authorized Signatory</strong> (Signature &amp; Stamp)</div>
        </div>"""

    sec_num_tl = 4 if chases_html else (3 if iqc_html else 2)
    auto_script = "<script>window.onload = () => setTimeout(() => window.print(), 250);</script>" if autoprint else ""

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Audit &amp; Disposition Packet — {_esc(packet.get('batch_no'))} ({_esc(packet.get('audit_id'))})</title>
<style>
  @page {{ size: A4 portrait; margin: 11mm 12mm; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #0f172a; font-size: 11.2px; line-height: 1.45; }}
  @media screen {{
    body {{ background: #e2e8f0; padding: 14px 12px 36px; }}
    .toolbar {{ max-width: 210mm; margin: 0 auto 10px; display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .sheet {{ max-width: 210mm; margin: 0 auto; background: #fff; padding: 12mm 13mm; box-shadow: 0 4px 20px rgba(15,23,42,0.16); border-radius: 4px; }}
  }}
  @media print {{
    body {{ background: #fff; padding: 0; }}
    .toolbar {{ display: none; }}
    .sheet {{ max-width: none; padding: 0; box-shadow: none; }}
  }}
  .btn {{ padding: 8px 15px; border: 0; border-radius: 6px; background: #1238e0; color: #fff; font-weight: 700; font-size: 12.5px; cursor: pointer; text-decoration: none; }}
  .btn-ghost {{ background: #fff; color: #0f172a; border: 1px solid #94a3b8; }}
  .hdr {{ border-bottom: 2px solid #0f172a; padding-bottom: 8px; margin-bottom: 10px; display: flex; justify-content: space-between; align-items: flex-end; gap: 12px; }}
  .hdr h1 {{ margin: 0; font-size: 16px; letter-spacing: -0.02em; }}
  .hdr .sub {{ color: #475569; font-size: 10px; margin-top: 2px; }}
  .hdr .right {{ text-align: right; font-size: 10px; line-height: 1.5; }}
  .verdict {{ padding: 9px 12px; border: 2px solid {v_border}; background: {v_bg}; color: {v_fg}; border-radius: 6px; margin-bottom: 9px; }}
  .verdict strong {{ font-size: 13px; }}
  .trust-strip {{ display: flex; justify-content: space-between; flex-wrap: wrap; gap: 6px 14px; padding: 6px 10px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 5px; font-size: 10px; color: #334155; margin-bottom: 10px; }}
  .meta {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px 12px; border: 1px solid #475569; padding: 8px 10px; background: #f8fafc; margin-bottom: 12px; }}
  h3 {{ margin: 12px 0 6px; font-size: 12px; border-bottom: 1px solid #cbd5e1; padding-bottom: 3px; color: #0f172a; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; font-size: 10.6px; }}
  th, td {{ border: 1px solid #334155; padding: 5px 6px; text-align: left; vertical-align: top; }}
  th {{ background: #e2e8f0; font-weight: 700; }}
  code {{ font-family: ui-monospace, Menlo, monospace; font-size: 0.92em; }}
  .chase-box {{ border: 1px solid #cbd5e1; border-left: 3.5px solid #1238e0; padding: 7px 9px; border-radius: 4px; margin-bottom: 8px; background: #fcfdff; }}
  .esig-ok {{ border: 1.5px solid #15803d; background: #f0fdf4; padding: 9px 11px; margin-top: 12px; border-radius: 5px; color: #166534; font-size: 10.8px; line-height: 1.55; page-break-inside: avoid; }}
  .sig-row {{ display: flex; justify-content: space-between; margin-top: 22px; gap: 22px; page-break-inside: avoid; }}
  .sig-box {{ flex: 1; border-top: 1px solid #0f172a; padding-top: 5px; text-align: center; font-size: 10.5px; }}
  .foot {{ margin-top: 14px; padding-top: 6px; border-top: 1px solid #cbd5e1; font-size: 9.2px; color: #64748b; display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; }}
</style></head><body>
  <div class="toolbar">
    <span style="font-size:12.5px;font-weight:600;color:#334155;">Batch Audit &amp; Disposition Packet · {_esc(packet.get('audit_id'))}</span>
    <div style="display:flex;gap:8px;">
      <a class="btn btn-ghost" href="/">← Back to Workbench</a>
      <button class="btn" onclick="window.print()">Print / Save Compliance PDF</button>
    </div>
  </div>
  <div class="sheet">
    <div class="hdr">
      <div>
        <h1>INCOMING MATERIAL QA AUDIT &amp; DISPOSITION PACKET</h1>
        <div class="sub">SpecGuard AI &middot; Deterministic Rule Verification (AI Extracts, Code Evaluates) &middot; ALCOA+ / 21 CFR Part 11 Ready</div>
      </div>
      <div class="right">
        <strong>Audit ID:</strong> <code>{_esc(packet.get('audit_id'))}</code><br/>
        <strong>Verified:</strong> {_esc(packet.get('created_at_ist'))}<br/>
        <strong>Packet SHA-256:</strong> <code>PKT-{packet_sha}</code>
      </div>
    </div>

    <div class="verdict">
      <strong>{_esc(packet.get('verdict'))}</strong><br/>
      <span>{_esc(report.get('summary') or '')}</span>
    </div>

    <div class="trust-strip">
      <div><strong>Source CoA SHA-256:</strong> <code>{_esc(packet.get('doc_sha256'))}</code></div>
      <div><strong>Data Posture:</strong> {_esc(retention_label)}</div>
      <div><strong>Engine:</strong> Deterministic Python Rule Evaluator</div>
    </div>

    <div class="meta">
      <div><strong>Material:</strong> {_esc(packet.get('material_name'))}</div>
      <div><strong>Supplier:</strong> {_esc(packet.get('supplier_name'))}</div>
      <div><strong>Batch No.:</strong> <code>{_esc(packet.get('batch_no'))}</code></div>
      <div><strong>Master Spec:</strong> {_esc(packet.get('spec_code') or spec.get('spec_code') or '—')}</div>
      <div><strong>Grade:</strong> {_esc(coa.get('pharmacopeia_grade') or '—')}</div>
      <div><strong>Mfg / Exp:</strong> {_esc(coa.get('mfg_date') or '—')} / {_esc(coa.get('exp_date') or '—')}</div>
    </div>

    <h3>1. Certificate of Analysis (CoA) Parameter Verification</h3>
    <table>
      <thead><tr><th>Parameter</th><th>Internal RMS</th><th>Vendor Spec</th><th>CoA Result</th><th style="width:82px;">Status</th><th>Deterministic Audit Note</th></tr></thead>
      <tbody>{''.join(param_rows)}</tbody>
    </table>

    {iqc_html}
    {chases_html}

    <h3>{sec_num_tl}. Chronological ALCOA+ Audit &amp; Disposition Timeline</h3>
    <table>
      <thead><tr><th style="width:128px;">Timestamp (IST)</th><th style="width:118px;">Event</th><th style="width:145px;">Actor</th><th>Detail</th></tr></thead>
      <tbody>{tl_rows}</tbody>
    </table>

    {esig_html}

    <div class="foot">
      <span>SpecGuard AI supports QA review and does not replace physical sampling or pharmacopeial laboratory testing.</span>
      <span>Packet Digest: <code>PKT-{packet_sha}</code></span>
    </div>
  </div>
  {auto_script}
</body></html>"""
