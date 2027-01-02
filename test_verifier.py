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
assert parse_vendor_spec_limits("Not less than 99.0% and Not more than 101.0%", "%") == (99.0, 101.0)
assert parse_vendor_spec_limits("NMT 0.003%", "ppm") == (None, 30.0)
assert parse_vendor_spec_limits("NMT 10 mg/kg", "ppm") == (None, 10.0)

# 2b. Real-world Indian CoA parsing edge cases (Ph. Eur.=EP, ND, Complies, Indian dates, HPLC individual vs total)
indian_coa = {
    "material_name": "Paracetamol 96% DC Granules",
    "supplier_name": "Indian API Supplier",
    "batch_no": "IND-REAL-01",
    "mfg_date": "Aug-25",
    "exp_date": "Jul-26",
    "pharmacopeia_grade": "Ph. Eur.-11.0 & BP-2025+",
    "tests": [
        {"parameter": "Description", "vendor_spec": "White free flowing granules", "result": "White free flowing granules", "unit": ""},
        {"parameter": "Water Content", "vendor_spec": "Not more than 1.0%", "result": "0.76%", "unit": "%"},
        {"parameter": "Loss On Drying", "vendor_spec": "Not more than 0.5%", "result": "0.42%", "unit": "%"},
        {"parameter": "Content of Paracetamol in DC Granules by UV", "vendor_spec": "94.5% to 97.5%", "result": "95.7%", "unit": "%"},
        {"parameter": "6.2 Assay by HPLC", "vendor_spec": "Not less than 99.0% and Not more than 101.0%", "result": "100.1%", "unit": "%"},
        {"parameter": "Related substances by HPLC Impurity J (4-chloroacetanilide)", "vendor_spec": "NMT 10 ppm", "result": "ND", "unit": "ppm"},
        {"parameter": "Related substances by HPLC Total Impurities", "vendor_spec": "NMT 0.1%", "result": "Not Detected", "unit": "%"},
        {"parameter": "Heavy metals", "vendor_spec": "Not more than 10 ppm", "result": "Complies", "unit": ""},
        {"parameter": "Sulphated Ash/Residue on Ignition", "vendor_spec": "Not more than 0.1% w/w", "result": "0.04% w/w", "unit": "% w/w"},
        {"parameter": "Identification 2.2 Melting Point", "vendor_spec": "About 169°C", "result": "171.0°C", "unit": "°C"},
    ],
}
ind_rep = verify_coa_against_spec(indian_coa, DEFAULT_MASTER_SPECS["paracetamol_api_usp"], [], {
    "receipt_date": "2025-09-01",
    "provided_declarations": ["BSE/TSE-Free", "Nitrosamine Risk Assessment", "Elemental Impurities (ICH Q3D)"],
})
assert ind_rep["verdict_code"] == "GREEN", (ind_rep["verdict_code"], ind_rep["findings"], ind_rep["iqc_checks"])

# Strict IQC declarations gate: omitting declarations must flag AMBER / OOT (never falsely PASS!)
ind_no_decl = verify_coa_against_spec(indian_coa, DEFAULT_MASTER_SPECS["paracetamol_api_usp"], [], {"receipt_date": "2025-09-01"})
assert ind_no_decl["verdict_code"] == "AMBER", ind_no_decl["verdict_code"]
decl_chk = next(c for c in ind_no_decl["iqc_checks"] if c["category"] == "Regulatory Declarations")
assert decl_chk["status"] == "OOT" and "Missing / unconfirmed" in decl_chk["note"], decl_chk
tot_imp = next(f for f in ind_rep["findings"] if f["key"] == "total_impurities")
assert tot_imp["status"] == "PASS" and tot_imp["vendor_spec"] == "NMT 0.1%", tot_imp
hm_f = next(f for f in ind_rep["findings"] if f["key"] == "heavy_metals")
assert hm_f["status"] == "PASS", hm_f
pharm_chk = next(c for c in ind_rep["iqc_checks"] if c["category"] == "Pharmacopeia")
assert pharm_chk["status"] == "PASS", pharm_chk

# Qualitative "Complies" against a LOOSER vendor Heavy Metals limit (NMT 20 ppm vs internal NMT 10 ppm) must flag REVIEW
indian_coa_loose_hm = dict(indian_coa, tests=[
    {**t, "vendor_spec": "Not more than 20 ppm"} if t["parameter"] == "Heavy metals" else t
    for t in indian_coa["tests"]
])
ind_loose_rep = verify_coa_against_spec(indian_coa_loose_hm, DEFAULT_MASTER_SPECS["paracetamol_api_usp"], [], {"receipt_date": "2025-09-01"})
hm_loose = next(f for f in ind_loose_rep["findings"] if f["key"] == "heavy_metals")
assert hm_loose["status"] == "REVIEW" and hm_loose["looser_vendor_spec"] is True, hm_loose

# Long month-name Indian CoA dates ("September 2021" -> "August 2026")
long_date_coa = dict(indian_coa, mfg_date="September 2021", exp_date="August 2026", pharmacopeia_grade="IP")
long_date_rep = verify_coa_against_spec(long_date_coa, DEFAULT_MASTER_SPECS["paracetamol_api_usp"], [], {"receipt_date": "2022-01-15"})
sl_chk = next(c for c in long_date_rep["iqc_checks"] if c["category"] == "PO / Shelf-Life")
assert sl_chk["status"] == "PASS", sl_chk
ip_chk = next(c for c in long_date_rep["iqc_checks"] if c["category"] == "Pharmacopeia")
assert ip_chk["status"] == "OOS", ip_chk

# 2c. Global supplier CoA edge cases (Sidley, Spectrum, Thermo Fisher)
# - Appearance = "Conform" with white description in vendor_spec -> PASS
# - Sidley dates ("Apr.03, 2020" -> "Apr 02, 2023") parsed for Shelf-Life
# - Duplicate unit case ("30CFU/g" + "cfu/g") not duplicated
sidley_coa = {
    "material_name": "Microcrystalline Cellulose PH101",
    "supplier_name": "SIDLEY CHEMICAL CO.,LTD",
    "batch_no": "20200403",
    "mfg_date": "Apr.03, 2020",
    "exp_date": "Apr 02, 2023",
    "pharmacopeia_grade": "USP35-NF30",
    "tests": [
        {"parameter": "Appearance", "vendor_spec": "White or almost white, fine powder.", "result": "Conform", "unit": ""},
        {"parameter": "Water Soluble Substances", "vendor_spec": "≤0.25%", "result": "0.17%", "unit": "%"},
        {"parameter": "Loss on drying", "vendor_spec": "≤5.0%", "result": "3.6%", "unit": "%"},
        {"parameter": "PH value", "vendor_spec": "5.5-7.0", "result": "6.7", "unit": ""},
        {"parameter": "Heavy metal", "vendor_spec": "≤0.001%", "result": "<0.001%", "unit": "%"},
        {"parameter": "Residue on ignition", "vendor_spec": "≤0.05%", "result": "0.03%", "unit": "%"},
        {"parameter": "TAMC", "vendor_spec": "≤100cfu/g", "result": "30CFU/g", "unit": "cfu/g"},
    ],
}
sidley_rep = verify_coa_against_spec(sidley_coa, DEFAULT_MASTER_SPECS["mcc_ph102_excipient"], [], {
    "receipt_date": "2020-05-01",
    "provided_declarations": ["BSE/TSE-Free", "Halal / Kosher", "Allergen-Free"],
})
assert sidley_rep["verdict_code"] == "GREEN", (sidley_rep["verdict_code"], sidley_rep["findings"], sidley_rep["iqc_checks"])
tamc_f = next(f for f in sidley_rep["findings"] if f["key"] == "microbial_tamc")
assert tamc_f["coa_result"] == "30CFU/g", tamc_f
assert any(c["category"] == "PO / Shelf-Life" and c["status"] == "PASS" for c in sidley_rep["iqc_checks"]), sidley_rep["iqc_checks"]

# - Thermo Fisher: SOLUBILITY IN WATER must NOT collide with WATER (H2O); EVAPORATION RESIDUE maps to Non-Volatile Residue; 11/Sep/2026 dates parsed
thermo_etoh = {
    "material_name": "ETHYL ALCOHOL, ABSOLUTE",
    "supplier_name": "Thermo Fisher Scientific",
    "batch_no": "264523",
    "mfg_date": "11/Sep/2026",
    "exp_date": "23/Jul/2027",
    "pharmacopeia_grade": "USP",
    "tests": [
        {"parameter": "APPEARANCE", "vendor_spec": "REPORT", "result": "Clear, Colorless liquid", "unit": ""},
        {"parameter": "ASSAY", "vendor_spec": ">= 99.5", "result": "99.9", "unit": "%"},
        {"parameter": "SOLUBILITY IN WATER", "vendor_spec": "IN PASS TEST", "result": "PASS TEST", "unit": "PASS/FAIL"},
        {"parameter": "WATER (H2O)", "vendor_spec": "<= 0.2", "result": "<0.2", "unit": "%"},
        {"parameter": "EVAPORATION RESIDUE", "vendor_spec": "<= 0.001", "result": "<0.001", "unit": "%"},
        {"parameter": "ELEMENTAL IMPURITIES", "vendor_spec": "", "result": "NO ELEMENTAL IMPURITIES PRESENT (M)", "unit": ""},
    ],
}
thermo_rep = verify_coa_against_spec(thermo_etoh, DEFAULT_MASTER_SPECS["ipa_pharma_solvent"], [], {
    "receipt_date": "2026-10-01",
    "provided_declarations": ["SDS / GHS Flammable (H225)", "Residual Solvents (ICH Q3C)"],
})
assert thermo_rep["verdict_code"] == "GREEN", (thermo_rep["verdict_code"], thermo_rep["findings"], thermo_rep["iqc_checks"])
assert any(c["category"] == "PO / Shelf-Life" and c["status"] == "PASS" for c in thermo_rep["iqc_checks"]), thermo_rep["iqc_checks"]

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
        # Verify /v1/recheck re-evaluates an already-extracted CoA instantly with zero AI calls
        rc_amber = client.post("/v1/recheck", json={
            "spec_id": "paracetamol_api_usp",
            "coa": indian_coa,
            "doc_sha256": "RECHECK123",
            "iqc_bundle": {"receipt_date": "2025-09-01", "provided_declarations": []},
        })
        assert rc_amber.status_code == 200 and rc_amber.json()["report"]["verdict_code"] == "AMBER", rc_amber.text
        rc_green = client.post("/v1/recheck", json={
            "spec_id": "paracetamol_api_usp",
            "coa": indian_coa,
            "doc_sha256": "RECHECK123",
            "iqc_bundle": {
                "receipt_date": "2025-09-01",
                "provided_declarations": ["BSE/TSE-Free", "Nitrosamine Risk Assessment", "Elemental Impurities (ICH Q3D)"],
            },
        })
        assert rc_green.status_code == 200 and rc_green.json()["report"]["verdict_code"] == "GREEN", rc_green.text
        assert rc_green.json()["cached"] is True

        # Unauthenticated GET /v1/bookings and /v1/admin/overview must be rejected (401)
        assert client.get("/v1/bookings").status_code == 401
        assert client.get("/v1/admin/overview").status_code == 401

        # 6. Multi-tenant Client Login, Sample Client Demo, Self-Serve Signup, Strict Isolation & Admin Console
        assert client.get("/login").status_code == 200 and "Enter Sample Client Workspace" in client.get("/login").text
        assert client.get("/signup").status_code == 200
        assert client.get("/admin").status_code == 200 and "SpecGuard Founder Admin" in client.get("/admin").text

        # Seed sample client into temp store & test 1-click demo login
        demo_res = client.post("/v1/auth/demo-login")
        assert demo_res.status_code == 200, demo_res.text
        me_demo = client.get("/v1/auth/me").json()
        assert me_demo["authenticated"] is True and me_demo["tenant"]["company_name"] == "Taloja Formulations Pvt. Ltd.", me_demo
        demo_specs = [s["spec_id"] for s in client.get("/v1/specs").json()["specs"]]
        assert "tfpl_paracetamol_strict" in demo_specs, demo_specs
        demo_chases = [c["case_id"] for c in client.get("/v1/chases").json()["chases"]]
        assert "CHASE-TFPL-01" in demo_chases and case_id not in demo_chases, demo_chases

        # Create a brand new private plant workspace via self-serve signup
        su_res = client.post("/v1/auth/signup", json={
            "company_name": "Sahyadri Formulations Pvt. Ltd.",
            "plant_location": "MIDC Tarapur",
            "full_name": "Vikram Joshi",
            "role": "QA Head",
            "email": "vikram@sahyadri-pharma.test",
            "password": "StrongPassword123",
        })
        assert su_res.status_code == 200, su_res.text
        # Save a private Master Spec and run a verification inside Sahyadri's workspace
        sp_save = client.post("/v1/specs", json={
            "spec_id": "sahyadri_private_api",
            "material_name": "Sahyadri Confidential API",
            "spec_code": "MS-SAH-001",
            "params": [{"key": "assay", "label": "Assay", "unit": "%", "min_val": 99.0, "max_val": 101.0}],
        })
        assert sp_save.status_code == 200, sp_save.text
        sah_ver = client.post("/v1/verify-demo/mcc_clean_release")
        assert sah_ver.status_code == 200
        sah_aid = sah_ver.json()["audit"]["audit_id"]
        assert client.get(f"/v1/packets/{sah_aid}").status_code == 200

        # Sign out -> Public Sandbox must NOT see Sahyadri's private spec, audit log, or packet (403!)
        client.post("/v1/auth/logout")
        assert client.get("/v1/auth/me").json()["authenticated"] is False
        pub_specs = [s["spec_id"] for s in client.get("/v1/specs").json()["specs"]]
        assert "sahyadri_private_api" not in pub_specs and "tfpl_paracetamol_strict" not in pub_specs, pub_specs
        assert client.get(f"/v1/packets/{sah_aid}").status_code == 403

        # Sample Client (demo_taloja) must also be blocked (403) from reading Sahyadri's private packet
        client.post("/v1/auth/demo-login")
        assert client.get(f"/v1/packets/{sah_aid}").status_code == 403
        client.post("/v1/auth/logout")

        # Sign back in as Sahyadri with email + password -> regains access
        li_res = client.post("/v1/auth/login", json={"email": "vikram@sahyadri-pharma.test", "password": "StrongPassword123"})
        assert li_res.status_code == 200, li_res.text
        assert "sahyadri_private_api" in [s["spec_id"] for s in client.get("/v1/specs").json()["specs"]]
        assert client.get(f"/v1/packets/{sah_aid}").status_code == 200
        client.post("/v1/auth/logout")

        # Admin Console login -> sees all tenants, bookings, packets, and can view any packet at 0 credits
        import os
        orig_tok = os.environ.get("SPECGUARD_ADMIN_TOKEN")
        os.environ["SPECGUARD_ADMIN_TOKEN"] = "test-admin-secret-99"
        try:
            assert client.post("/v1/admin/login", json={"token": "wrong"}).status_code == 401
            assert client.post("/v1/admin/login", json={"token": "test-admin-secret-99"}).status_code == 200
            ov = client.get("/v1/admin/overview")
            assert ov.status_code == 200, ov.text
            ov_json = ov.json()
            assert ov_json["stats"]["total_tenants"] >= 2
            assert ov_json["stats"]["signup_tenants"] == 1
            assert ov_json["stats"]["total_bookings"] == 1
            assert client.get(f"/v1/packets/{sah_aid}").status_code == 200
        finally:
            if orig_tok is None:
                os.environ.pop("SPECGUARD_ADMIN_TOKEN", None)
            else:
                os.environ["SPECGUARD_ADMIN_TOKEN"] = orig_tok
    finally:
        specguard_app.chase_store = orig_store

print("All SpecGuard verifier + silent looser-spec + vendor chase + packet + security + booking + multi-tenant auth + admin tests PASSED!")
