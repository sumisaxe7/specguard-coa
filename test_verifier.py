"""Run: python test_verifier.py"""
from engine.samples import DEMO_COA_CASES, HISTORICAL_BATCHES
from engine.verifier import DEFAULT_MASTER_SPECS, canonicalize_param, verify_coa_against_spec

# "ph" inside "physical" must not turn an appearance test into a pH test
assert canonicalize_param("Physical Appearance") == "appearance"
assert canonicalize_param("pH (10% slurry)") == "ph"

EXPECTED = {"paracetamol_vendor_trap": ("RED", 0), "mcc_clean_release": ("GREEN", 0), "ipa_unit_conversion_trap": ("RED", 0)}
for demo_id, (code, missing) in EXPECTED.items():
    d = DEMO_COA_CASES[demo_id]
    r = verify_coa_against_spec(d["coa"], DEFAULT_MASTER_SPECS[d["spec_id"]], HISTORICAL_BATCHES.get(d["spec_id"], []), d["iqc_bundle"])
    assert (r["verdict_code"], r["counts"]["missing"]) == (code, missing), (demo_id, r["verdict_code"], r["counts"])
print("ok")
