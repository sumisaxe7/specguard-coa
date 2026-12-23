"""Deterministic Pharma / Chemical Supplier CoA Verification Engine (OOS + OOT + Unit Normalization).

Compares extracted Supplier CoA test results against a plant's internal Master Specification
(ignoring the supplier's own 'Complies' stamp), normalizes units (% <-> ppm <-> mg/kg) and
parameter synonyms (LOD <-> Moisture, Assay <-> Purity), and detects Out-of-Trend (OOT) drift
across historical batches from the same supplier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional, Tuple


# Canonical synonym map for common Pharma / API / Chemical CoA parameters
PARAM_SYNONYMS: Dict[str, List[str]] = {
    "assay": ["assay", "purity", "assay (on dried basis)", "assay (hplc)", "active content", "potency", "content"],
    "lod": ["loss on drying", "lod", "moisture", "water content", "water by kf", "karl fischer", "kf moisture", "water"],
    "heavy_metals": ["heavy metals", "heavy metal", "lead", "pb", "elemental impurities"],
    "total_impurities": ["total impurities", "related substances", "total related substances", "impurities", "organic impurities"],
    "residue_on_ignition": ["residue on ignition", "roi", "sulphated ash", "sulfated ash", "ash content"],
    "ph": ["ph", "ph (1% solution)", "ph (5% solution)", "ph value", "acidity / alkalinity"],
    "melting_point": ["melting point", "melting range", "mp"],
    "microbial_tamc": ["tamc", "total aerobic microbial count", "microbial count", "total plate count", "tpc"],
    "appearance": ["appearance", "description", "physical appearance", "color", "colour"],
}


def canonicalize_param(name: str) -> str:
    clean = re.sub(r"\s+", " ", (name or "").strip().lower())
    for canon, aliases in PARAM_SYNONYMS.items():
        for alias in aliases:
            if clean == alias or alias in clean:
                return canon
    return re.sub(r"[^a-z0-9]+", "_", clean).strip("_")


def parse_numeric_value(raw: Any) -> Tuple[Optional[float], str]:
    """Parses numeric value and unit from strings like '99.4 % w/w', '< 10 ppm', '0.68%', 'NMT 0.5%'."""
    if raw is None:
        return None, ""
    if isinstance(raw, (int, float)):
        return float(raw), ""
    s = str(raw).strip()
    if not s:
        return None, ""
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", s)
    if not m:
        return None, ""
    val = float(m.group(1))
    low = s.lower()
    if "ppm" in low or "mg/kg" in low or "ug/g" in low or "µg/g" in low:
        unit = "ppm"
    elif "%" in low or "percent" in low:
        unit = "%"
    elif "cfu" in low:
        unit = "cfu/g"
    elif "°c" in low or "deg" in low or " c" in low:
        unit = "°C"
    else:
        unit = ""
    return val, unit


def convert_unit(val: float, from_unit: str, to_unit: str) -> Tuple[float, bool]:
    """Converts compatible concentration units (% <-> ppm). Returns (converted_val, converted_ok)."""
    fu = (from_unit or "").strip().lower()
    tu = (to_unit or "").strip().lower()
    if not fu or not tu or fu == tu:
        return val, True
    if fu == "%" and tu == "ppm":
        return round(val * 10000.0, 4), True
    if fu == "ppm" and tu == "%":
        return round(val / 10000.0, 6), True
    return val, False


@dataclass
class SpecParam:
    key: str
    label: str
    unit: str = "%"
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    expected_text: Optional[str] = None
    pharmacopeia: str = "USP / IP"
    critical: bool = True


DEFAULT_MASTER_SPECS: Dict[str, Dict[str, Any]] = {
    "paracetamol_api_usp": {
        "spec_id": "paracetamol_api_usp",
        "material_name": "Paracetamol (Acetaminophen) API — Grade USP/IP",
        "spec_code": "MS-API-014 (Rev 4.2)",
        "category": "Pharma API",
        "params": [
            asdict(SpecParam("appearance", "Appearance / Description", "", expected_text="white crystalline powder", critical=False)),
            asdict(SpecParam("assay", "Assay (on dried basis)", "%", min_val=98.5, max_val=101.0)),
            asdict(SpecParam("lod", "Loss on Drying (LOD / Moisture)", "%", max_val=0.50)),
            asdict(SpecParam("total_impurities", "Total Related Substances / Impurities", "%", max_val=0.20)),
            asdict(SpecParam("heavy_metals", "Heavy Metals (as Pb)", "ppm", max_val=10.0)),
            asdict(SpecParam("residue_on_ignition", "Residue on Ignition (ROI)", "%", max_val=0.10)),
            asdict(SpecParam("melting_point", "Melting Range", "°C", min_val=168.0, max_val=172.0, critical=False)),
        ],
    },
    "mcc_ph102_excipient": {
        "spec_id": "mcc_ph102_excipient",
        "material_name": "Microcrystalline Cellulose (MCC PH-102) Excipient",
        "spec_code": "MS-EXC-029 (Rev 2.1)",
        "category": "Pharma Excipient",
        "params": [
            asdict(SpecParam("appearance", "Appearance", "", expected_text="white", critical=False)),
            asdict(SpecParam("lod", "Loss on Drying (Moisture)", "%", max_val=5.0)),
            asdict(SpecParam("ph", "pH (10% slurry)", "", min_val=5.5, max_val=7.0)),
            asdict(SpecParam("heavy_metals", "Heavy Metals", "ppm", max_val=10.0)),
            asdict(SpecParam("residue_on_ignition", "Residue on Ignition", "%", max_val=0.05)),
            asdict(SpecParam("microbial_tamc", "Total Aerobic Microbial Count (TAMC)", "cfu/g", max_val=100.0)),
        ],
    },
    "ipa_pharma_solvent": {
        "spec_id": "ipa_pharma_solvent",
        "material_name": "Isopropyl Alcohol (IPA) — Pharma / Specialty Grade",
        "spec_code": "MS-CHM-008 (Rev 3.0)",
        "category": "Specialty Chemical",
        "params": [
            asdict(SpecParam("appearance", "Appearance", "", expected_text="clear colorless liquid", critical=False)),
            asdict(SpecParam("assay", "Assay (Purity by GC)", "%", min_val=99.5, max_val=100.0)),
            asdict(SpecParam("lod", "Water Content (Karl Fischer)", "%", max_val=0.20)),
            asdict(SpecParam("residue_on_ignition", "Non-Volatile Residue", "ppm", max_val=20.0)),
            asdict(SpecParam("heavy_metals", "Heavy Metals", "ppm", max_val=1.0)),
        ],
    },
}


def verify_coa_against_spec(
    extracted_coa: Dict[str, Any],
    master_spec: Dict[str, Any],
    historical_batches: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Runs deterministic OOS (Out-of-Spec) and OOT (Out-of-Trend) verification."""
    historical_batches = historical_batches or []
    raw_tests = extracted_coa.get("tests") or []

    # Index extracted tests by canonical key
    extracted_by_key: Dict[str, Dict[str, Any]] = {}
    for t in raw_tests:
        if not isinstance(t, dict):
            continue
        ck = canonicalize_param(t.get("parameter") or t.get("name") or "")
        if ck and ck not in extracted_by_key:
            extracted_by_key[ck] = t

    findings: List[Dict[str, Any]] = []
    oos_count = 0
    oot_count = 0
    missing_count = 0
    vendor_trap_count = 0

    for sp in master_spec.get("params") or []:
        key = sp["key"]
        label = sp["label"]
        spec_unit = sp.get("unit") or ""
        min_v = sp.get("min_val")
        max_v = sp.get("max_val")
        exp_txt = (sp.get("expected_text") or "").strip().lower()
        spec_str = _format_spec_limit(min_v, max_v, spec_unit, sp.get("expected_text"))

        match = extracted_by_key.get(key)
        if not match:
            missing_count += 1
            findings.append({
                "key": key,
                "parameter": label,
                "internal_spec": spec_str,
                "vendor_spec": "—",
                "coa_result": "MISSING",
                "normalized_value": None,
                "unit": spec_unit,
                "vendor_claim": "—",
                "status": "MISSING",
                "reason": "Parameter required by internal Master Spec was not found on supplier CoA.",
                "trend_points": [],
            })
            continue

        raw_res = str(match.get("result") or "").strip()
        vendor_spec = str(match.get("vendor_spec") or "").strip() or "—"
        vendor_claim = str(match.get("vendor_status") or "").strip() or "Complies"
        raw_unit = str(match.get("unit") or "").strip()

        status = "PASS"
        reason = "Within internal Master Specification."
        norm_val: Optional[float] = None
        trend_points: List[Dict[str, Any]] = []

        if min_v is not None or max_v is not None:
            num, parsed_unit = parse_numeric_value(raw_res)
            eff_unit = raw_unit or parsed_unit or spec_unit
            if num is None:
                status = "REVIEW"
                reason = f"Could not parse numeric value from '{raw_res}'."
            else:
                conv_val, ok_unit = convert_unit(num, eff_unit, spec_unit)
                norm_val = conv_val
                if not ok_unit:
                    status = "REVIEW"
                    reason = f"Unit mismatch: CoA reported '{eff_unit}', internal spec expects '{spec_unit}'."
                else:
                    # Check OOS
                    if min_v is not None and conv_val < float(min_v):
                        status = "OOS"
                        diff = round(float(min_v) - conv_val, 4)
                        reason = f"OUT OF SPEC (Low): {conv_val} {spec_unit} is {diff} {spec_unit} below internal min ({min_v} {spec_unit})."
                    elif max_v is not None and conv_val > float(max_v):
                        status = "OOS"
                        diff = round(conv_val - float(max_v), 4)
                        reason = f"OUT OF SPEC (High): {conv_val} {spec_unit} exceeds internal max ({max_v} {spec_unit}) by +{diff} {spec_unit}."

                    if status == "OOS" and any(w in vendor_claim.lower() for w in ("pass", "compli", "ok", "conform")):
                        vendor_trap_count += 1
                        reason += " ⚠️ VENDOR SPEC TRAP: Supplier marked 'Complies' against a looser vendor spec!"

                    # Build historical trend & check OOT if PASS
                    hist_vals: List[Tuple[str, float]] = []
                    for hb in historical_batches[-8:]:
                        hv = hb.get("values", {}).get(key)
                        if hv is not None:
                            hist_vals.append((str(hb.get("batch_no") or "Prev"), float(hv)))
                    for bno, hv in hist_vals:
                        trend_points.append({"batch": bno, "value": hv})
                    cur_batch = str(extracted_coa.get("batch_no") or "Current")
                    trend_points.append({"batch": cur_batch, "value": conv_val, "current": True})

                    if status == "PASS" and len(hist_vals) >= 3:
                        recent = [v for _, v in hist_vals[-3:]] + [conv_val]
                        # Upward drift toward max limit
                        if max_v is not None and recent[0] < recent[1] < recent[2] < recent[3]:
                            pct_of_max = (conv_val / float(max_v)) * 100.0 if float(max_v) > 0 else 0.0
                            if pct_of_max >= 75.0:
                                status = "OOT"
                                reason = (
                                    f"OUT OF TREND (Upward Drift): 4 consecutive rising batches "
                                    f"({' → '.join(str(x) for x in recent)} {spec_unit}), now at {pct_of_max:.0f}% of max limit ({max_v} {spec_unit})."
                                )
                        # Downward drift toward min limit
                        elif min_v is not None and recent[0] > recent[1] > recent[2] > recent[3]:
                            margin = conv_val - float(min_v)
                            span = (float(max_v) - float(min_v)) if max_v is not None else max(1.0, float(min_v) * 0.05)
                            if margin <= span * 0.25:
                                status = "OOT"
                                reason = (
                                    f"OUT OF TREND (Downward Drift): 4 consecutive declining batches "
                                    f"({' → '.join(str(x) for x in recent)} {spec_unit}), approaching min limit ({min_v} {spec_unit})."
                                )
        elif exp_txt:
            low_res = raw_res.lower()
            if exp_txt not in low_res and not any(tok in low_res for tok in exp_txt.split()[:2]):
                status = "OOS"
                reason = f"Text mismatch: expected '{sp.get('expected_text')}', got '{raw_res}'."

        if status == "OOS":
            oos_count += 1
        elif status == "OOT":
            oot_count += 1

        findings.append({
            "key": key,
            "parameter": label,
            "internal_spec": spec_str,
            "vendor_spec": vendor_spec,
            "coa_result": f"{raw_res} {raw_unit}".strip() if raw_unit and raw_unit not in raw_res else raw_res,
            "normalized_value": norm_val,
            "unit": spec_unit,
            "vendor_claim": vendor_claim,
            "status": status,
            "reason": reason,
            "trend_points": trend_points,
        })

    if oos_count > 0:
        verdict = "QUARANTINE / REJECT (OOS)"
        verdict_code = "RED"
        summary = (
            f"HOLD BATCH: {oos_count} Out-of-Specification (OOS) failure(s) detected"
            + (f" — including {vendor_trap_count} Vendor Spec Trap(s) where supplier claimed 'Complies'!" if vendor_trap_count else ".")
        )
    elif oot_count > 0 or missing_count > 0:
        verdict = "CONDITIONAL REVIEW (OOT / MISSING)"
        verdict_code = "AMBER"
        summary = f"QA REVIEW REQUIRED: 0 OOS failures, but {oot_count} Out-of-Trend (OOT) drift alert(s) and {missing_count} missing parameter(s)."
    else:
        verdict = "APPROVED FOR RELEASE"
        verdict_code = "GREEN"
        summary = "ALL CLEAR: Every CoA parameter meets internal Master Specification with no OOT drift."

    rejection_email = _build_rejection_notice(extracted_coa, master_spec, findings) if oos_count > 0 or oot_count > 0 else ""

    return {
        "verdict": verdict,
        "verdict_code": verdict_code,
        "summary": summary,
        "counts": {
            "total": len(findings),
            "pass": sum(1 for f in findings if f["status"] == "PASS"),
            "oos": oos_count,
            "oot": oot_count,
            "missing": missing_count,
            "vendor_traps": vendor_trap_count,
        },
        "findings": findings,
        "rejection_email": rejection_email,
    }


def _format_spec_limit(
    min_val: Optional[float],
    max_val: Optional[float],
    unit: str,
    expected_text: Optional[str],
) -> str:
    u = f" {unit}" if unit else ""
    if min_val is not None and max_val is not None:
        return f"{min_val} – {max_val}{u}"
    if max_val is not None:
        return f"NMT {max_val}{u}"
    if min_val is not None:
        return f"NLT {min_val}{u}"
    return expected_text or "—"


def _build_rejection_notice(
    coa: Dict[str, Any],
    spec: Dict[str, Any],
    findings: List[Dict[str, Any]],
) -> str:
    issues = [f for f in findings if f["status"] in ("OOS", "OOT", "MISSING")]
    if not issues:
        return ""
    supplier = coa.get("supplier_name") or "Supplier Quality Team"
    mat = coa.get("material_name") or spec.get("material_name") or "Raw Material"
    batch = coa.get("batch_no") or "N/A"
    lines = [
        f"Subject: QA {'Non-Conformance / Quarantine Hold' if any(i['status'] == 'OOS' for i in issues) else 'Out-of-Trend Quality Alert'} — {mat} (Batch: {batch})",
        "",
        f"Dear {supplier},",
        "",
        f"During incoming QA verification of {mat} (Batch No: {batch}) against our internal Master Specification ({spec.get('spec_code', 'Internal Spec')}), the following discrepancy(s) were flagged:",
        "",
    ]
    for idx, f in enumerate(issues, start=1):
        lines.append(
            f"{idx}. [{f['status']}] {f['parameter']}: CoA Result = {f['coa_result']} | "
            f"Our Internal Spec = {f['internal_spec']} (Vendor Spec: {f['vendor_spec']}). {f['reason']}"
        )
    lines.extend([
        "",
        "Action Required:",
        "- This batch has been placed on QA Quarantine Hold pending your investigation.",
        "- Please share root-cause analysis (RCA), re-test data, and CAPA / replacement batch details within 48 hours.",
        "",
        "Regards,",
        "Quality Assurance Department",
    ])
    return "\n".join(lines)

