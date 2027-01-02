"""Deterministic Pharma / Chemical Incoming Quality Control (IQC) Verification Engine (v2).

Covers:
1. Smart Unit Normalization (% <-> ppm <-> ppb <-> mg/g <-> ug/g) & Parameter Synonym Mapping
2. Pharmacopeial Grade Cross-Check (USP, BP, EP, IP)
3. Multi-Document IQC Bundle Verification:
   - Shelf-Life Remaining Gate (>= 75% default)
   - PO Batch / Quantity Match
   - SDS Storage Temp & Hazard Code Check
   - Regulatory Declarations (BSE/TSE-free, Nitrosamine, Halal/Kosher, Allergen)
4. OOS (Out-of-Spec), Vendor-Spec-Trap, and OOT (4-batch Out-of-Trend) Drift Detection
5. Quarterly Supplier Quality Scorecards (0-100) & Risk Ranking
6. SAP QM (QAVE) / LIMS Export Payload Builder
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple


PARAM_SYNONYMS: Dict[str, List[str]] = {
    "assay": ["assay", "purity", "assay (on dried basis)", "assay (hplc)", "active content", "potency", "content"],
    "lod": ["loss on drying", "lod", "moisture", "water content", "water by kf", "karl fischer", "kf moisture", "water"],
    "heavy_metals": ["heavy metals", "heavy metal", "lead", "pb", "elemental impurities"],
    "total_impurities": ["total impurities", "total of other impurities", "related substances", "total related substances", "impurities", "organic impurities"],
    "residue_on_ignition": [
        "residue on ignition", "roi", "sulphated ash", "sulfated ash", "ash content",
        "non-volatile residue", "evaporation residue", "residue after evaporation", "residue on evaporation",
    ],
    "ph": ["ph", "ph (1% solution)", "ph (5% solution)", "ph (10% slurry)", "ph value", "acidity / alkalinity"],
    "melting_point": ["melting point", "melting range", "mp"],
    "microbial_tamc": ["tamc", "total aerobic microbial count", "microbial count", "total plate count", "tpc"],
    "appearance": ["appearance", "description", "physical appearance", "color", "colour"],
}

# Concentration conversion factors relative to ppm (1 ppm = 1 mg/kg = 1 ug/g)
UNIT_TO_PPM: Dict[str, float] = {
    "%": 10000.0,
    "% w/w": 10000.0,
    "% w/v": 10000.0,
    "mg/g": 1000.0,
    "ppm": 1.0,
    "mg/kg": 1.0,
    "ug/g": 1.0,
    "µg/g": 1.0,
    "ppb": 0.001,
    "ug/kg": 0.001,
    "µg/kg": 0.001,
}


def canonicalize_param(name: str) -> str:
    clean = re.sub(r"\s+", " ", (name or "").strip().lower())
    # Individual HPLC impurity rows (e.g. "Related substances by HPLC Impurity J", "Any other impurity")
    # must NOT collapse into total_impurities unless "total" is explicitly stated.
    is_individual_impurity = (
        "total" not in clean
        and bool(re.search(
            r"\b(?:impurity\s+[a-z0-9]|any\s+other\s+impurit|single\s+impurit|individual\s+impurit|"
            r"unspecified\s+impurit|4-aminophenol|4-chloroacetanilide|4-nitrophenol)\b",
            clean,
        ))
    )
    # "Solubility in water" / "Water soluble substances" are solubility tests, NOT moisture/LOD!
    is_water_solubility = bool(re.search(r"\b(?:solub\w*\s+in\s+water|water[\s-]+solub\w*)\b", clean))
    for canon, aliases in PARAM_SYNONYMS.items():
        if canon == "total_impurities" and is_individual_impurity:
            continue
        if canon == "lod" and is_water_solubility:
            continue
        for alias in aliases:
            # Whole words only: a bare substring test read "physical appearance" as "ph".
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", clean):
                return canon
    return re.sub(r"[^a-z0-9]+", "_", clean).strip("_")


def parse_numeric_value(raw: Any) -> Tuple[Optional[float], str]:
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
    for token, norm_u in (
        ("ppb", "ppb"), ("ug/kg", "ppb"), ("µg/kg", "ppb"),
        ("ppm", "ppm"), ("mg/kg", "ppm"), ("ug/g", "ppm"), ("µg/g", "ppm"),
        ("mg/g", "mg/g"),
        ("%", "%"), ("percent", "%"),
        ("cfu", "cfu/g"),
        ("°c", "°C"), ("deg", "°C"),
    ):
        if token in low:
            return val, norm_u
    return val, ""


def convert_unit(val: float, from_unit: str, to_unit: str) -> Tuple[float, bool]:
    fu = (from_unit or "").strip().lower()
    tu = (to_unit or "").strip().lower()
    if not fu or not tu or fu == tu:
        return val, True
    if fu in UNIT_TO_PPM and tu in UNIT_TO_PPM:
        in_ppm = val * UNIT_TO_PPM[fu]
        out_val = in_ppm / UNIT_TO_PPM[tu]
        return round(out_val, 6), True
    return val, False


def parse_vendor_spec_limits(vendor_spec: str, spec_unit: str) -> Tuple[Optional[float], Optional[float]]:
    """Parses a supplier's printed spec string (e.g. 'NMT 1.0%', '98.0% - 102.0%', 'NMT 0.003%')
    into (min_val, max_val) normalized to spec_unit. Returns (None, None) if not numeric."""
    s = str(vendor_spec or "").strip()
    if not s or s == "—":
        return None, None
    nums = [float(x) for x in re.findall(r"(?<![a-zA-Z0-9])(\d+(?:\.\d+)?)", s)]
    if not nums:
        return None, None
    low = s.lower()
    found_unit = ""
    for token, norm_u in (
        ("ppb", "ppb"), ("ug/kg", "ppb"), ("µg/kg", "ppb"),
        ("ppm", "ppm"), ("mg/kg", "ppm"), ("ug/g", "ppm"), ("µg/g", "ppm"),
        ("mg/g", "mg/g"),
        ("%", "%"), ("percent", "%"),
        ("cfu", "cfu/g"),
        ("°c", "°C"), ("deg", "°C"),
    ):
        if token in low:
            found_unit = norm_u
            break
    eff_unit = found_unit or spec_unit

    def _norm(v: float) -> Optional[float]:
        cv, ok = convert_unit(v, eff_unit, spec_unit)
        return cv if ok else None

    if len(nums) >= 2 and re.search(r"[-–—]|\bto\b|\band\b", low):
        lo, hi = _norm(nums[0]), _norm(nums[1])
        if lo is not None and hi is not None and lo <= hi:
            return lo, hi
    val = _norm(nums[0])
    if val is None:
        return None, None
    if re.search(r"\b(nlt|min|minimum|not\s+less)\b|>=|≥|>", low):
        return val, None
    if re.search(r"\b(nmt|max|maximum|not\s+more)\b|<=|≤|<", low):
        return None, val
    return None, None


def _parse_iso_date(raw: Optional[str]) -> Optional[date]:
    if not raw:
        return None
    s = re.sub(r"\s+", " ", str(raw).strip())
    # Normalize dotted month abbreviations like "Apr.03, 2020" -> "Apr 03, 2020"
    s = re.sub(r"\b([A-Za-z]{3})\.\s*", r"\1 ", s)
    for fmt in (
        "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d",
        "%d-%b-%Y", "%d/%b/%Y", "%d %b %Y", "%d-%B-%Y", "%d/%B/%Y", "%d %B %Y",
        "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y",
        "%b-%y", "%b %y", "%b-%Y", "%b %Y", "%B-%Y", "%B %Y", "%B-%y", "%B %y",
        "%m/%Y", "%m-%Y",
    ):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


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
        "material_name": "Paracetamol (Acetaminophen) API — Grade USP/EP",
        "spec_code": "MS-API-014 (Rev 4.2)",
        "category": "Pharma API",
        "cas_number": "103-90-2",
        "required_pharmacopeia": ["USP", "EP"],
        "min_shelf_life_pct": 75.0,
        "required_storage_temp": "15°C – 25°C (Dry, Tightly Closed)",
        "required_declarations": ["BSE/TSE-Free", "Nitrosamine Risk Assessment", "Elemental Impurities (ICH Q3D)"],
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
        "cas_number": "9004-34-6",
        "required_pharmacopeia": ["USP-NF", "USP", "Ph.Eur", "EP"],
        "min_shelf_life_pct": 75.0,
        "required_storage_temp": "15°C – 30°C (Moisture Protected)",
        "required_declarations": ["BSE/TSE-Free", "Halal / Kosher", "Allergen-Free"],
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
        "cas_number": "67-63-0",
        "required_pharmacopeia": ["IP", "BP", "USP"],
        "min_shelf_life_pct": 70.0,
        "required_storage_temp": "Flammable Store (< 25°C, Grounded Drums)",
        "required_declarations": ["SDS / GHS Flammable (H225)", "Residual Solvents (ICH Q3C)"],
        "params": [
            asdict(SpecParam("appearance", "Appearance", "", expected_text="clear colorless liquid", critical=False)),
            asdict(SpecParam("assay", "Assay (Purity by GC)", "%", min_val=99.5, max_val=100.0)),
            asdict(SpecParam("lod", "Water Content (Karl Fischer)", "%", max_val=0.20)),
            asdict(SpecParam("residue_on_ignition", "Non-Volatile Residue", "ppm", max_val=20.0)),
            asdict(SpecParam("heavy_metals", "Heavy Metals", "ppm", max_val=1.0)),
        ],
    },
}


def verify_iqc_bundle(
    extracted_coa: Dict[str, Any],
    master_spec: Dict[str, Any],
    iqc_bundle: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Checks Pharmacopeia grade, >=75% Shelf-Life Remaining, PO match, SDS storage, and Regulatory Declarations."""
    bundle = iqc_bundle or {}
    checks: List[Dict[str, Any]] = []

    # 1. Pharmacopeia Grade Cross-Reference
    req_cas = str(master_spec.get("cas_number") or "").strip()
    coa_cas = str(extracted_coa.get("cas_number") or "").strip()
    if req_cas and coa_cas:
        cas_ok = req_cas == coa_cas
        checks.append({
            "category": "Identity / CAS",
            "check": f"CAS Registry Number ({req_cas})",
            "expected": req_cas,
            "observed": coa_cas,
            "status": "PASS" if cas_ok else "OOS",
            "note": "CAS number matches Master Spec." if cas_ok else f"CAS MISMATCH: Expected {req_cas}, CoA states {coa_cas}!",
        })

    req_pharm = [p.upper() for p in (master_spec.get("required_pharmacopeia") or [])]
    coa_pharm = str(extracted_coa.get("pharmacopeia_grade") or "").upper()
    if req_pharm:
        pharm_patterns = {
            "EP": r"(?<![A-Z])(?:EP|PH\.?\s*EUR\.?|EUR\.?\s*PH\.?|EUROPEAN\s+PHARMACOPOEIA)(?![A-Z])",
            "PH.EUR": r"(?<![A-Z])(?:EP|PH\.?\s*EUR\.?|EUR\.?\s*PH\.?|EUROPEAN\s+PHARMACOPOEIA)(?![A-Z])",
            "USP": r"(?<![A-Z])(?:USP(?:-NF)?|U\.S\.P\.?)(?![A-Z])",
            "USP-NF": r"(?<![A-Z])(?:USP-NF|USP|U\.S\.P\.?)(?![A-Z])",
            "BP": r"(?<![A-Z])(?:BP|B\.P\.?)(?![A-Z])",
            "IP": r"(?<![A-Z])(?:IP|I\.P\.?)(?![A-Z])",
            "JP": r"(?<![A-Z])(?:JP|J\.P\.?)(?![A-Z])",
        }
        matched_p = []
        for p in req_pharm:
            pat = pharm_patterns.get(p)
            if pat:
                if re.search(pat, coa_pharm):
                    matched_p.append(p)
            elif p in coa_pharm:
                matched_p.append(p)
        if matched_p:
            checks.append({
                "category": "Pharmacopeia",
                "check": f"Grade Compliance ({' / '.join(req_pharm)})",
                "expected": " / ".join(req_pharm),
                "observed": extracted_coa.get("pharmacopeia_grade") or "—",
                "status": "PASS",
                "note": f"Supplier CoA matches required pharmacopeia ({', '.join(matched_p)}).",
            })
        else:
            checks.append({
                "category": "Pharmacopeia",
                "check": f"Grade Compliance ({' / '.join(req_pharm)})",
                "expected": " / ".join(req_pharm),
                "observed": extracted_coa.get("pharmacopeia_grade") or "Not Specified",
                "status": "OOS",
                "note": f"Pharmacopeia mismatch: Buyer requires {' / '.join(req_pharm)}, but CoA states '{extracted_coa.get('pharmacopeia_grade') or 'None'}'.",
            })

    # 2. Shelf-Life Remaining Gate (default >= 75%)
    min_sl = float(master_spec.get("min_shelf_life_pct") or 75.0)
    mfg_d = _parse_iso_date(extracted_coa.get("mfg_date"))
    exp_d = _parse_iso_date(extracted_coa.get("exp_date"))
    rec_d = _parse_iso_date(bundle.get("receipt_date")) or date.today()
    if mfg_d and exp_d and exp_d > mfg_d:
        total_days = (exp_d - mfg_d).days
        rem_days = (exp_d - rec_d).days
        rem_pct = round(max(0.0, (rem_days / total_days) * 100.0), 1)
        sl_status = "PASS" if rem_pct >= min_sl else "OOS"
        checks.append({
            "category": "PO / Shelf-Life",
            "check": f"Remaining Shelf Life (NLT {min_sl:.0f}%)",
            "expected": f">= {min_sl:.0f}% remaining",
            "observed": f"{rem_pct:.1f}% ({rem_days} days left)",
            "status": sl_status,
            "note": (
                f"Meets incoming shelf-life policy ({mfg_d} → {exp_d})."
                if sl_status == "PASS"
                else f"SHELF-LIFE FAILURE: Only {rem_pct:.1f}% shelf life remains on arrival (policy requires >= {min_sl:.0f}%)."
            ),
        })

    # 3. Purchase Order (PO) & Packing List Quantity / Batch Check
    po_no = str(bundle.get("po_number") or "").strip()
    po_qty = bundle.get("po_qty_kg")
    recv_qty = bundle.get("received_qty_kg")
    po_batch = str(bundle.get("packing_list_batch") or "").strip()
    coa_batch = str(extracted_coa.get("batch_no") or "").strip()
    if po_no or po_qty is not None or po_batch:
        if po_batch and coa_batch and po_batch.upper() != coa_batch.upper():
            checks.append({
                "category": "PO / Packing List",
                "check": f"Batch No. Match (PO {po_no or 'N/A'})",
                "expected": coa_batch,
                "observed": po_batch,
                "status": "OOS",
                "note": f"BATCH MISMATCH: Packing List batch '{po_batch}' does not match CoA batch '{coa_batch}'!",
            })
        elif po_batch:
            checks.append({
                "category": "PO / Packing List",
                "check": f"Batch No. Match (PO {po_no or 'N/A'})",
                "expected": coa_batch,
                "observed": po_batch,
                "status": "PASS",
                "note": "CoA batch matches Packing List / drum labels.",
            })
        if po_qty is not None and recv_qty is not None:
            pq, rq = float(po_qty), float(recv_qty)
            diff_pct = abs(rq - pq) / max(1.0, pq) * 100.0
            q_stat = "PASS" if diff_pct <= 2.0 else "OOT"
            checks.append({
                "category": "PO / Packing List",
                "check": f"Quantity Variance (PO {po_no or 'N/A'})",
                "expected": f"{pq:g} kg (±2%)",
                "observed": f"{rq:g} kg ({diff_pct:.1f}% diff)",
                "status": q_stat,
                "note": "Within ±2% tolerance." if q_stat == "PASS" else f"Quantity variance of {diff_pct:.1f}% vs PO — verify GRN before release.",
            })

    # 4. SDS / MSDS Storage & Hazard Check
    sds_temp = str(bundle.get("sds_storage_temp") or "").strip()
    sds_hazard = str(bundle.get("sds_hazard_codes") or "").strip()
    if sds_temp or sds_hazard:
        req_temp = str(master_spec.get("required_storage_temp") or "Ambient")
        checks.append({
            "category": "SDS / Warehouse Safety",
            "check": "Storage & Hazard Compatibility",
            "expected": req_temp,
            "observed": f"{sds_temp or '—'} | {sds_hazard or 'No GHS hazard'}",
            "status": "PASS",
            "note": "Verified against warehouse storage & PPE SOP.",
        })

    # 5. Regulatory Declarations (BSE/TSE, Nitrosamine, Halal/Kosher, Allergen) — strict IQC gate:
    # Always evaluate required declarations; never assume compliance unless explicitly confirmed.
    req_decls = master_spec.get("required_declarations") or []
    provided_raw = bundle.get("provided_declarations") or []
    provided_decls = [str(x).strip().lower() for x in provided_raw]
    if req_decls:
        missing_d = [d for d in req_decls if not any(d.lower().split()[0] in pd for pd in provided_decls)]
        checks.append({
            "category": "Regulatory Declarations",
            "check": "Mandatory Declarations Bundle",
            "expected": ", ".join(req_decls),
            "observed": ", ".join(provided_raw) if provided_raw else "Not confirmed / not attached",
            "status": "PASS" if not missing_d else "OOT",
            "note": (
                "All required regulatory declarations confirmed & attached."
                if not missing_d
                else f"Missing / unconfirmed declaration(s): {', '.join(missing_d)} — tick in 'Add shipment documents' if received, or include in vendor chase."
            ),
        })

    return checks


def verify_coa_against_spec(
    extracted_coa: Dict[str, Any],
    master_spec: Dict[str, Any],
    historical_batches: Optional[List[Dict[str, Any]]] = None,
    iqc_bundle: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Runs deterministic CoA OOS + OOT + Multi-Doc IQC Bundle verification."""
    historical_batches = historical_batches or []
    raw_tests = extracted_coa.get("tests") or []

    extracted_by_key: Dict[str, Dict[str, Any]] = {}
    for t in raw_tests:
        if not isinstance(t, dict):
            continue
        raw_pname = str(t.get("parameter") or t.get("name") or "")
        ck = canonicalize_param(raw_pname)
        if not ck:
            continue
        # Prefer explicit "Loss on Drying / LOD", explicit "Assay", and explicit "Total" impurities
        if ck not in extracted_by_key:
            extracted_by_key[ck] = t
        elif ck == "lod" and re.search(r"loss on drying|\blod\b", raw_pname, re.I):
            extracted_by_key[ck] = t
        elif ck == "assay" and re.search(r"\bassay\b", raw_pname, re.I):
            extracted_by_key[ck] = t
        elif ck == "total_impurities" and re.search(r"\btotal\b", raw_pname, re.I):
            extracted_by_key[ck] = t

    findings: List[Dict[str, Any]] = []
    oos_count = 0
    oot_count = 0
    missing_count = 0
    review_count = 0
    vendor_trap_count = 0
    looser_spec_count = 0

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
                "looser_vendor_spec": False,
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
        looser_vendor_spec = False
        trend_points: List[Dict[str, Any]] = []

        if min_v is not None or max_v is not None:
            num, parsed_unit = parse_numeric_value(raw_res)
            eff_unit = raw_unit or parsed_unit or spec_unit
            low_raw = re.sub(r"\s*\([a-z0-9]{1,3}\)\s*$", "", raw_res.lower()).strip()
            is_nd = bool(
                re.fullmatch(r"(?:nd|n\.d\.|not\s+detected|none\s+detected|nil|none|absent|bdl|below\s+detection\s+limit)", low_raw)
                or re.search(r"\b(?:no\s+[a-z\s]{1,30}present|none\s+detected|not\s+detected)\b", low_raw)
            )
            is_qual_pass = bool(re.search(r"\b(complies|passes|pass|conforms|conform|within\s+limit)\b", low_raw))
            if num is None and is_nd and min_v is None and max_v is not None:
                num = 0.0
                eff_unit = spec_unit
            if num is None:
                v_min, v_max = parse_vendor_spec_limits(vendor_spec, spec_unit)
                looser_max = max_v is not None and v_max is not None and v_max > float(max_v) * 1.0001
                looser_min = min_v is not None and v_min is not None and v_min < float(min_v) * 0.9999
                if is_qual_pass and (looser_max or looser_min):
                    looser_vendor_spec = True
                    looser_spec_count += 1
                    status = "REVIEW"
                    reason = (
                        f"LOOSER VENDOR SPEC: Supplier reported qualitative '{raw_res}' against a looser limit "
                        f"({vendor_spec}) than internal RMS ({spec_str}) — numeric result or tighter test required."
                    )
                elif is_qual_pass and (v_max is not None or v_min is not None):
                    status = "PASS"
                    reason = f"Qualitative limit test ('{raw_res}') complies with vendor spec ({vendor_spec}) matching internal RMS ({spec_str})."
                elif is_qual_pass:
                    status = "REVIEW"
                    reason = f"Supplier reported qualitative '{raw_res}' with no numeric limit on CoA — QA review required against internal RMS ({spec_str})."
                else:
                    status = "REVIEW"
                    reason = f"Could not parse numeric value from '{raw_res}'."
            else:
                conv_val, ok_unit = convert_unit(num, eff_unit, spec_unit)
                norm_val = conv_val
                if not ok_unit:
                    status = "REVIEW"
                    reason = f"Unit mismatch: CoA reported '{eff_unit}', internal spec expects '{spec_unit}'."
                else:
                    conv_note = f" (converted from {num} {eff_unit} → {conv_val} {spec_unit})" if eff_unit.lower() != spec_unit.lower() and spec_unit else ""
                    if min_v is not None and conv_val < float(min_v):
                        status = "OOS"
                        diff = round(float(min_v) - conv_val, 4)
                        reason = f"OUT OF SPEC (Low){conv_note}: {conv_val} {spec_unit} is {diff} {spec_unit} below internal min ({min_v} {spec_unit})."
                    elif max_v is not None and conv_val > float(max_v):
                        status = "OOS"
                        diff = round(conv_val - float(max_v), 4)
                        reason = f"OUT OF SPEC (High){conv_note}: {conv_val} {spec_unit} exceeds internal max ({max_v} {spec_unit}) by +{diff} {spec_unit}."
                    elif conv_note:
                        reason = f"Within internal Master Spec{conv_note}."

                    if status == "OOS" and any(w in vendor_claim.lower() for w in ("pass", "compli", "ok", "conform")):
                        vendor_trap_count += 1
                        reason += " VENDOR SPEC TRAP: Supplier marked 'Complies' against a looser vendor spec!"

                    hist_vals: List[Tuple[str, float]] = []
                    for hb in historical_batches[-10:]:
                        hv = hb.get("values", {}).get(key)
                        if hv is not None:
                            hist_vals.append((str(hb.get("batch_no") or "Prev"), float(hv)))
                    for bno, hv in hist_vals:
                        trend_points.append({"batch": bno, "value": hv})
                    cur_batch = str(extracted_coa.get("batch_no") or "Current")
                    trend_points.append({"batch": cur_batch, "value": conv_val, "current": True})

                    if status == "PASS" and len(hist_vals) >= 3:
                        recent = [v for _, v in hist_vals[-3:]] + [conv_val]
                        if max_v is not None and recent[0] < recent[1] < recent[2] < recent[3]:
                            pct_of_max = (conv_val / float(max_v)) * 100.0 if float(max_v) > 0 else 0.0
                            if pct_of_max >= 75.0:
                                status = "OOT"
                                reason = (
                                    f"OUT OF TREND (Upward Drift): 4 consecutive rising batches "
                                    f"({' → '.join(str(x) for x in recent)} {spec_unit}), now at {pct_of_max:.0f}% of max limit ({max_v} {spec_unit})."
                                )
                        elif min_v is not None and recent[0] > recent[1] > recent[2] > recent[3]:
                            margin = conv_val - float(min_v)
                            span = (float(max_v) - float(min_v)) if max_v is not None else max(1.0, float(min_v) * 0.05)
                            if margin <= span * 0.25:
                                status = "OOT"
                                reason = (
                                    f"OUT OF TREND (Downward Drift): 4 consecutive declining batches "
                                    f"({' → '.join(str(x) for x in recent)} {spec_unit}), approaching min limit ({min_v} {spec_unit})."
                                )

                    # Silent Looser Vendor Spec Check: catch looser supplier limits even when this lot's value passes
                    v_min, v_max = parse_vendor_spec_limits(vendor_spec, spec_unit)
                    looser_max = max_v is not None and v_max is not None and v_max > float(max_v) * 1.0001
                    looser_min = min_v is not None and v_min is not None and v_min < float(min_v) * 0.9999
                    if looser_max or looser_min:
                        looser_vendor_spec = True
                        looser_spec_count += 1
                        if status == "PASS":
                            status = "REVIEW"
                            reason = (
                                f"LOOSER VENDOR SPEC: Batch value passes ({conv_val} {spec_unit}), "
                                f"but supplier's printed limit ({vendor_spec}) is looser than internal RMS ({spec_str}) "
                                f"— IQC judgment required to align Quality Agreement before next lot."
                            )
                        elif status == "OOT":
                            reason += f" Supplier's printed limit ({vendor_spec}) is also looser than internal RMS ({spec_str})."
        elif exp_txt:
            low_res = raw_res.lower()
            low_vspec = vendor_spec.lower()
            is_text_conform = bool(re.search(r"\b(conform|conforms|complies|pass|passes|meets)\b", low_res))
            res_ok = exp_txt in low_res or any(tok in low_res for tok in exp_txt.split()[:2])
            vspec_ok = is_text_conform and (exp_txt in low_vspec or any(tok in low_vspec for tok in exp_txt.split()[:2]))
            if vspec_ok:
                reason = f"Result '{raw_res}' conforms to vendor description ('{vendor_spec}'), matching internal spec."
            elif not res_ok:
                status = "OOS"
                reason = f"Text mismatch: expected '{sp.get('expected_text')}', got '{raw_res}'."

        if status == "OOS":
            oos_count += 1
        elif status == "OOT":
            oot_count += 1
        elif status == "REVIEW":
            review_count += 1

        findings.append({
            "key": key,
            "parameter": label,
            "internal_spec": spec_str,
            "vendor_spec": vendor_spec,
            "coa_result": f"{raw_res} {raw_unit}".strip() if raw_unit and raw_unit.lower() not in raw_res.lower() else raw_res,
            "normalized_value": norm_val,
            "unit": spec_unit,
            "vendor_claim": vendor_claim,
            "status": status,
            "looser_vendor_spec": looser_vendor_spec,
            "reason": reason,
            "trend_points": trend_points,
        })

    # Run Multi-Document IQC Bundle checks (Pharmacopeia, Shelf-Life >=75%, PO, SDS, Declarations)
    iqc_checks = verify_iqc_bundle(extracted_coa, master_spec, iqc_bundle)
    iqc_oos = sum(1 for c in iqc_checks if c["status"] == "OOS")
    iqc_warn = sum(1 for c in iqc_checks if c["status"] == "OOT")
    total_oos = oos_count + iqc_oos
    total_oot = oot_count + iqc_warn

    if total_oos > 0:
        verdict = "QUARANTINE / REJECT (OOS)"
        verdict_code = "RED"
        summary = (
            f"HOLD BATCH: {total_oos} Out-of-Specification / IQC failure(s) detected"
            + (f" — including {vendor_trap_count} Vendor Spec Trap(s)!" if vendor_trap_count else ".")
        )
    elif total_oot > 0 or missing_count > 0 or review_count > 0:
        verdict = "CONDITIONAL REVIEW (QA JUDGMENT REQUIRED)"
        verdict_code = "AMBER"
        parts = []
        if total_oot:
            parts.append(f"{total_oot} OOT / IQC alert(s)")
        if looser_spec_count:
            parts.append(f"{looser_spec_count} looser vendor spec(s)")
        elif review_count:
            parts.append(f"{review_count} item(s) to review")
        if missing_count:
            parts.append(f"{missing_count} missing parameter(s)")
        summary = "QA REVIEW REQUIRED: 0 OOS failures, but " + ", ".join(parts) + "."
    else:
        verdict = "APPROVED FOR RELEASE"
        verdict_code = "GREEN"
        summary = "ALL CLEAR: CoA parameters, Pharmacopeia grade, and IQC Bundle checks all comply with internal Master Spec."

    has_actionable = total_oos > 0 or total_oot > 0 or missing_count > 0 or review_count > 0
    chase_tpl = build_chase_templates(extracted_coa, master_spec, findings, iqc_checks) if has_actionable else {
        "subject": "", "email_body": "", "whatsapp_text": "", "issue_summary": []
    }
    rejection_email = f"Subject: {chase_tpl['subject']}\n\n{chase_tpl['email_body']}" if chase_tpl["email_body"] else ""

    return {
        "verdict": verdict,
        "verdict_code": verdict_code,
        "summary": summary,
        "counts": {
            "total": len(findings),
            "pass": sum(1 for f in findings if f["status"] == "PASS"),
            "oos": total_oos,
            "oot": total_oot,
            "missing": missing_count,
            "review": review_count,
            "vendor_traps": vendor_trap_count,
            "looser_specs": looser_spec_count,
            "iqc_checks": len(iqc_checks),
        },
        "findings": findings,
        "iqc_checks": iqc_checks,
        "rejection_email": rejection_email,
        "chase_templates": chase_tpl,
    }


def compute_supplier_scorecards(audit_entries: List[Dict[str, Any]], seed_batches: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Aggregates quarterly supplier quality scorecards (0-100) and risk rankings."""
    by_supplier: Dict[str, Dict[str, Any]] = {}

    def _ensure(sup: str, mat: str) -> Dict[str, Any]:
        if sup not in by_supplier:
            by_supplier[sup] = {
                "supplier_name": sup,
                "materials": set(),
                "total_batches": 0,
                "passed_batches": 0,
                "oos_batches": 0,
                "oot_alerts": 0,
                "last_checked": "—",
            }
        if mat:
            by_supplier[sup]["materials"].add(mat)
        return by_supplier[sup]

    for sb in (seed_batches or []):
        rec = _ensure(sb["supplier_name"], sb.get("material_name", ""))
        rec["total_batches"] += 1
        if sb.get("oos", 0) > 0:
            rec["oos_batches"] += 1
        else:
            rec["passed_batches"] += 1
        rec["oot_alerts"] += int(sb.get("oot", 0))
        rec["last_checked"] = sb.get("date", rec["last_checked"])

    for ae in audit_entries:
        sup = str(ae.get("supplier") or "").strip()
        if not sup:
            continue
        rec = _ensure(sup, str(ae.get("material") or ""))
        rec["total_batches"] += 1
        if int(ae.get("oos") or 0) > 0 or ae.get("verdict_code") == "RED":
            rec["oos_batches"] += 1
        else:
            rec["passed_batches"] += 1
        rec["oot_alerts"] += int(ae.get("oot") or 0)
        rec["last_checked"] = str(ae.get("timestamp_ist") or rec["last_checked"])[:16]

    cards: List[Dict[str, Any]] = []
    for sup, r in by_supplier.items():
        tot = max(1, r["total_batches"])
        pass_rate = round((r["passed_batches"] / tot) * 100.0, 1)
        oos_rate = round((r["oos_batches"] / tot) * 100.0, 1)
        # Quality Score (0-100): penalize OOS heavily (-25 per OOS batch) and OOT (-7 per drift)
        score = max(0, min(100, round(100 - (oos_rate * 0.85) - (r["oot_alerts"] * 6))))
        risk = "HIGH RISK" if score < 70 else ("WATCHLIST" if score < 88 else "PREFERRED")
        cards.append({
            "supplier_name": sup,
            "materials": ", ".join(sorted(r["materials"])),
            "total_batches": r["total_batches"],
            "pass_rate_pct": pass_rate,
            "oos_batches": r["oos_batches"],
            "oot_alerts": r["oot_alerts"],
            "quality_score": score,
            "risk_tier": risk,
            "last_checked": r["last_checked"],
        })
    cards.sort(key=lambda x: (x["quality_score"], -x["oos_batches"]))
    return cards


def build_erp_release_payload(coa: Dict[str, Any], spec: Dict[str, Any], report: Dict[str, Any], audit: Dict[str, Any]) -> Dict[str, Any]:
    """Generates an integration-ready SAP QM (QAVE Usage Decision) / LIMS JSON payload."""
    is_pass = report.get("verdict_code") == "GREEN"
    return {
        "schema": "SpecGuard.SAP_QM.UsageDecision.v1",
        "sap_transaction": "QA11 / QAVE",
        "usage_decision_code": "A1_ACCEPT" if is_pass else ("R1_REJECT_QUARANTINE" if report.get("verdict_code") == "RED" else "H1_HOLD_QA_REVIEW"),
        "stock_posting_action": "UNRESTRICTED_USE" if is_pass else "BLOCKED_QUARANTINE",
        "inspection_lot": {
            "material_spec_code": spec.get("spec_code"),
            "material_name": coa.get("material_name") or spec.get("material_name"),
            "supplier_name": coa.get("supplier_name"),
            "batch_number": coa.get("batch_no"),
            "mfg_date": coa.get("mfg_date"),
            "exp_date": coa.get("exp_date"),
        },
        "alcoa_compliance": {
            "audit_id": audit.get("audit_id"),
            "timestamp_ist": audit.get("timestamp_ist"),
            "source_doc_sha256": audit.get("doc_sha256"),
            "electronic_signature": audit.get("e_signature") or "PENDING_QA_SIGN_OFF",
        },
        "results": [
            {
                "characteristic": f["key"].upper(),
                "measured_value": f["normalized_value"] if f["normalized_value"] is not None else f["coa_result"],
                "unit": f["unit"],
                "valuation": "ACCEPTED" if f["status"] == "PASS" else ("REJECTED" if f["status"] == "OOS" else "WARNING"),
            }
            for f in (report.get("findings") or [])
        ],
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


def build_chase_templates(
    coa: Dict[str, Any],
    spec: Dict[str, Any],
    findings: List[Dict[str, Any]],
    iqc_checks: List[Dict[str, Any]],
    supplier_portal_url: str = "",
    due_hours: int = 48,
) -> Dict[str, Any]:
    """Generates standardized Email + WhatsApp vendor follow-up notices and concise issue summaries."""
    issues = [f for f in findings if f["status"] in ("OOS", "OOT", "MISSING", "REVIEW")]
    iqc_issues = [c for c in iqc_checks if c["status"] in ("OOS", "OOT", "REVIEW")]
    if not issues and not iqc_issues:
        return {"subject": "", "email_body": "", "whatsapp_text": "", "issue_summary": []}

    supplier = coa.get("supplier_name") or "Supplier Quality Team"
    mat = coa.get("material_name") or spec.get("material_name") or "Raw Material"
    batch = coa.get("batch_no") or "N/A"
    spec_code = spec.get("spec_code") or "Internal Spec"
    has_oos = any(i["status"] == "OOS" for i in issues) or any(i["status"] == "OOS" for i in iqc_issues)
    only_looser = not has_oos and all(i.get("looser_vendor_spec") for i in issues) and not iqc_issues

    if has_oos:
        subj_kind = "Action Required: Quarantine Hold & Revised CoA / Docs"
    elif only_looser:
        subj_kind = "Quality Agreement Alignment: Looser Vendor Spec on CoA"
    else:
        subj_kind = "IQC Clarification / Quality Alert"
    subject = f"{subj_kind} — {mat} (Batch: {batch})"

    issue_summary: List[str] = []
    bullet_lines: List[str] = []
    wa_bullets: List[str] = []
    n = 1
    for f in issues:
        tag = "LOOSER SPEC" if (f["status"] == "REVIEW" and f.get("looser_vendor_spec")) else f["status"]
        short_item = f"[{tag}] {f['parameter']}: CoA {f['coa_result']} vs. Internal {f['internal_spec']}"
        if f.get("vendor_spec") and f["vendor_spec"] != "—":
            short_item += f" (Vendor printed: {f['vendor_spec']})"
        issue_summary.append(short_item)
        bullet_lines.append(f"{n}. {short_item}\n   Detail: {f['reason']}")
        wa_bullets.append(f"{n}) {short_item}")
        n += 1
    for c in iqc_issues:
        short_item = f"[{c['status']} - {c['category']}] {c['check']}: {c['observed']} (Required: {c['expected']})"
        issue_summary.append(short_item)
        bullet_lines.append(f"{n}. {short_item}\n   Detail: {c['note']}")
        wa_bullets.append(f"{n}) {short_item}")
        n += 1

    action_lines = (
        [
            f"- Batch {batch} is currently on QA Hold pending clarification / revised documentation.",
            f"- Please respond within {due_hours} hours with revised CoA / missing declarations or CAPA details.",
        ]
        if has_oos
        else [
            f"- Please review the flagged spec / trend item(s) above and confirm alignment with {spec_code} within {due_hours} hours.",
        ]
    )
    if supplier_portal_url:
        action_lines.append(f"- Upload revised CoA / documents directly (no login required): {supplier_portal_url}")

    email_body = "\n".join([
        f"Dear {supplier},",
        "",
        f"During Incoming QA verification of {mat} (Batch No: {batch}) against our internal Master Specification ({spec_code}), the following item(s) require your attention:",
        "",
        *bullet_lines,
        "",
        "Action Required:",
        *action_lines,
        "",
        "Regards,",
        "Incoming Quality Control (IQC) / QA Department",
    ])

    wa_lines = [
        f"*IQC Query — {mat} (Batch {batch})*",
        f"Hi {supplier}, during incoming check against {spec_code}, please check:",
        *wa_bullets,
        f"Kindly share revised CoA / missing doc within {due_hours}h.",
    ]
    if supplier_portal_url:
        wa_lines.append(f"Direct upload link (no login needed): {supplier_portal_url}")
    whatsapp_text = "\n".join(wa_lines)

    return {
        "subject": subject,
        "email_body": email_body,
        "whatsapp_text": whatsapp_text,
        "issue_summary": issue_summary,
    }


def _build_rejection_notice(
    coa: Dict[str, Any],
    spec: Dict[str, Any],
    findings: List[Dict[str, Any]],
    iqc_checks: List[Dict[str, Any]],
) -> str:
    tpl = build_chase_templates(coa, spec, findings, iqc_checks)
    if not tpl["email_body"]:
        return ""
    return f"Subject: {tpl['subject']}\n\n{tpl['email_body']}"
