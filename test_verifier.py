"""Run: python test_verifier.py"""
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

import app as specguard_app
from engine.chases import ChaseStore
from engine.samples import DEMO_COA_CASES, HISTORICAL_BATCHES
from engine.verifier import (
    DEFAULT_MASTER_SPECS,
    canonicalize_param,
    parse_vendor_spec_limits,
    verify_coa_against_spec,
)

# 1. Parameter canonicalization safety
assert canonicalize_param("Physical Appearance") == "appearance"
assert canonicalize_param("pH (10% slurry)") == "ph"

# 2. Vendor spec limit parser + unit conversion
assert parse_vendor_spec_limits("NMT 1.0%", "%") == (None, 1.0)
assert parse_vendor_spec_limits("NLT 98.5%", "%") == (98.5, None)
assert parse_vendor_spec_limits("98.0% – 102.0%", "%") == (98.0, 102.0)
assert parse_vendor_spec_limits("NMT 0.003%", "ppm") == (None, 30.0)
assert parse_vendor_spec_limits("NMT 10 mg/kg", "ppm") == (None, 10.0)

# 3. Built-in demos behave as expected
EXPECTED = {"paracetamol_vendor_trap": ("RED", 0), "mcc_clean_release": ("GREEN", 0), "ipa_unit_conversion_trap": ("RED", 0)}
for demo_id, (code, missing) in EXPECTED.items():
    d = DEMO_COA_CASES[demo_id]
    r = verify_coa_against_spec(d["coa"], DEFAULT_MASTER_SPECS[d["spec_id"]], HISTORICAL_BATCHES.get(d["spec_id"], []), d["iqc_bundle"])
    assert (r["verdict_code"], r["counts"]["missing"]) == (code, missing), (demo_id, r["verdict_code"], r["counts"])
    if demo_id == "paracetamol_vendor_trap":
        assay_f = next(f for f in r["findings"] if f["key"] == "assay")
        assert assay_f["status"] == "REVIEW" and assay_f["looser_vendor_spec"] is True, assay_f
    if demo_id == "mcc_clean_release":
        assert r["counts"]["looser_specs"] == 0, r["counts"]

# 4. Silent Looser Vendor Spec on an otherwise all-passing batch must trigger AMBER / REVIEW
silent_lot = {
    "material_name": "Paracetamol API",
    "supplier_name": "Silent Spec Vendor",
    "batch_no": "PARA-SILENT-01",
    "mfg_date": "2026-12-10",
    "exp_date": "2029-12-09",
    "pharmacopeia_grade": "USP / EP",
    "tests": [
        {"parameter": "Physical Appearance", "vendor_spec": "White crystalline powder", "result": "White crystalline powder", "unit": ""},
        {"parameter": "Assay", "vendor_spec": "98.5% – 101.0%", "result": "99.4%", "unit": "%"},
        # Value 0.42% PASSES internal NMT 0.50%, BUT vendor printed NMT 1.0%!
        {"parameter": "Loss on Drying (LOD)", "vendor_spec": "NMT 1.0%", "result": "0.42%", "unit": "%"},
        {"parameter": "Total Related Substances", "vendor_spec": "NMT 0.20%", "result": "0.08%", "unit": "%"},
        {"parameter": "Heavy Metals", "vendor_spec": "NMT 10 ppm", "result": "3.0 ppm", "unit": "ppm"},
        {"parameter": "Sulphated Ash (ROI)", "vendor_spec": "NMT 0.10%", "result": "0.04%", "unit": "%"},
        {"parameter": "Melting Point", "vendor_spec": "168°C – 172°C", "result": "169.5°C", "unit": "°C"},
    ],
}
silent_bundle = {
    "po_number": "PO-101",
    "po_qty_kg": 100,
    "received_qty_kg": 100,
    "packing_list_batch": "PARA-SILENT-01",
    "receipt_date": "2026-12-23",
    "sds_storage_temp": "15°C – 25°C Dry Store",
    "provided_declarations": ["BSE/TSE-Free", "Nitrosamine Risk Assessment", "Elemental Impurities (ICH Q3D)"],
}
silent_rep = verify_coa_against_spec(silent_lot, DEFAULT_MASTER_SPECS["paracetamol_api_usp"], [], silent_bundle)
assert silent_rep["verdict_code"] == "AMBER", silent_rep["verdict_code"]
assert silent_rep["counts"]["oos"] == 0 and silent_rep["counts"]["looser_specs"] == 1, silent_rep["counts"]
lod_f = next(f for f in silent_rep["findings"] if f["key"] == "lod")
assert lod_f["status"] == "REVIEW" and lod_f["looser_vendor_spec"] is True, lod_f
assert "LOOSER VENDOR SPEC" in lod_f["reason"], lod_f["reason"]
assert silent_rep["chase_templates"]["whatsapp_text"], "Expected WhatsApp chase draft for looser vendor spec"

# 5. End-to-end Vendor Chase + Zero-Login Magic Link + Revision Diff API flow (isolated temp SQLite DB)
with tempfile.TemporaryDirectory() as tmpdir:
    orig_store = specguard_app.chase_store
    try:
        specguard_app.chase_store = ChaseStore(Path(tmpdir) / "test_chases.db")
        client = TestClient(specguard_app.app)

        # Verify demo lot -> open vendor chase
        v_res = client.post("/v1/verify-demo/paracetamol_vendor_trap")
        assert v_res.status_code == 200
        vp = v_res.json()

        c_res = client.post("/v1/chases", json={
            "audit_id": vp["audit"]["audit_id"],
            "spec_id": vp["spec"]["spec_id"],
            "material_name": vp["coa"]["material_name"],
            "spec_code": vp["spec"]["spec_code"],
            "batch_no": vp["coa"]["batch_no"],
            "supplier_name": vp["coa"]["supplier_name"],
            "supplier_email": "qa@vendor.test",
            "supplier_whatsapp": "+91 98200 12345",
            "due_hours": 48,
            "created_by": "QA Head",
            "coa": vp["coa"],
            "findings": vp["report"]["findings"],
            "iqc_checks": vp["report"]["iqc_checks"],
        })
        assert c_res.status_code == 200, c_res.text
        created = c_res.json()
        case_id = created["case_id"]
        assert f"/supplier?case={case_id}" in created["magic_url"]
        assert created["magic_url"] in created["chase"]["email_body"]
        assert created["magic_url"] in created["chase"]["whatsapp_text"]

        # Fetch case for zero-login supplier portal
        g_res = client.get(f"/v1/chases/{case_id}")
        assert g_res.status_code == 200
        assert len(g_res.json()["chase"]["issue_summary"]) >= 3

        # Log a reminder
        r_res = client.post(f"/v1/chases/{case_id}/remind", json={"actor": "QA Head", "channel": "whatsapp"})
        assert r_res.status_code == 200
        assert r_res.json()["chase"]["reminder_count"] == 1

        # Submit clean revised CoA via the magic link endpoint -> verify Before/After diff
        s_res = client.post(f"/v1/chases/{case_id}/submit-revised", json={"actor": "Supplier Portal", "simulate_clean": True})
        assert s_res.status_code == 200, s_res.text
        sp = s_res.json()
        assert sp["gate_status"] == "CLEARED_TO_SHIP", sp["gate_status"]
        assert sp["chase"]["chase_status"] == "revised_received"
        assert len(sp["diff"]) >= 3 and all(d["fixed"] for d in sp["diff"]), sp["diff"]

        # Resolve chase
        z_res = client.post(f"/v1/chases/{case_id}/status", json={"status": "resolved", "actor": "QA Head", "notes": "All fixed"})
        assert z_res.status_code == 200
        assert z_res.json()["chase"]["chase_status"] == "resolved"

        # Verify summary counts
        l_res = client.get("/v1/chases")
        assert l_res.status_code == 200
        assert l_res.json()["summary"]["resolved"] == 1

        # E-sign the revised lot and verify the One-Click Audit & Disposition Packet includes diff, timeline & e-sign
        rev_aid = sp["audit"]["audit_id"]
        es_res = client.post(f"/v1/audit/{rev_aid}/esign", json={
            "signer_name": "Dr. Anita Deshmukh",
            "signer_role": "QA Head",
            "meaning": "QA Release Approval",
            "pin_confirm": "4321",
            "comment": "Verified revised CoA diff",
        })
        assert es_res.status_code == 200
        pkt_res = client.get(f"/v1/packets/{rev_aid}")
        assert pkt_res.status_code == 200
        pkt_html = pkt_res.text
        assert "INCOMING MATERIAL QA AUDIT &amp; DISPOSITION PACKET" in pkt_html
        assert "Dr. Anita Deshmukh" in pkt_html
        assert "CFR11-" in pkt_html
        assert case_id in pkt_html
        assert "Before (Initial CoA)" in pkt_html
        assert "Chronological ALCOA+ Audit &amp; Disposition Timeline" in pkt_html

        # Verify /security, /nda, and /book walkthrough booking flow
        sec_res = client.get("/security")
        assert sec_res.status_code == 200 and "Zero Data Retention" in sec_res.text
        nda_res = client.get("/nda")
        assert nda_res.status_code == 200 and "MUTUAL NON-DISCLOSURE AGREEMENT" in nda_res.text
        bk_page = client.get("/book")
        assert bk_page.status_code == 200 and "Test SpecGuard live" in bk_page.text
        bk_post = client.post("/v1/book", json={
            "track": "coa_stress_test",
            "full_name": "Rajesh Kulkarni",
            "work_email": "rajesh@taloja-pharma.example",
            "company": "Taloja Formulation Unit",
            "preferred_date": "2027-01-05",
            "preferred_slot": "Afternoon (2:00 – 5:00 PM IST)",
            "monthly_coas": "50 – 200 / month",
        })
        assert bk_post.status_code == 200 and bk_post.json()["booking"]["booking_id"].startswith("BOOK-")
        # Unauthenticated GET /v1/bookings must be rejected (401)
        assert client.get("/v1/bookings").status_code == 401
    finally:
        specguard_app.chase_store = orig_store

print("All SpecGuard verifier + silent looser-spec + vendor chase + packet + security + booking tests PASSED!")
