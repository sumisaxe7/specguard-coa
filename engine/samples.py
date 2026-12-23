"""Built-in Realistic Pharma & Chemical CoA + IQC Bundle Demo Cases + Historical Batch Data."""

from __future__ import annotations

from typing import Any, Dict, List


HISTORICAL_BATCHES: Dict[str, List[Dict[str, Any]]] = {
    "paracetamol_api_usp": [
        {"batch_no": "PARA-26-081", "date": "2026-08-14", "values": {"assay": 99.6, "lod": 0.24, "total_impurities": 0.06, "heavy_metals": 3.0, "residue_on_ignition": 0.04}},
        {"batch_no": "PARA-26-094", "date": "2026-09-22", "values": {"assay": 99.4, "lod": 0.29, "total_impurities": 0.09, "heavy_metals": 3.5, "residue_on_ignition": 0.05}},
        {"batch_no": "PARA-26-107", "date": "2026-10-30", "values": {"assay": 99.3, "lod": 0.36, "total_impurities": 0.13, "heavy_metals": 4.0, "residue_on_ignition": 0.05}},
        {"batch_no": "PARA-26-119", "date": "2026-11-28", "values": {"assay": 99.1, "lod": 0.44, "total_impurities": 0.15, "heavy_metals": 4.2, "residue_on_ignition": 0.06}},
    ],
    "mcc_ph102_excipient": [
        {"batch_no": "MCC-26-410", "date": "2026-09-10", "values": {"lod": 3.2, "ph": 6.2, "heavy_metals": 2.0, "residue_on_ignition": 0.02, "microbial_tamc": 20.0}},
        {"batch_no": "MCC-26-438", "date": "2026-10-18", "values": {"lod": 3.4, "ph": 6.1, "heavy_metals": 2.2, "residue_on_ignition": 0.02, "microbial_tamc": 25.0}},
        {"batch_no": "MCC-26-462", "date": "2026-11-21", "values": {"lod": 3.1, "ph": 6.3, "heavy_metals": 2.1, "residue_on_ignition": 0.01, "microbial_tamc": 18.0}},
    ],
    "ipa_pharma_solvent": [
        {"batch_no": "IPA-26-701", "date": "2026-09-05", "values": {"assay": 99.8, "lod": 0.08, "residue_on_ignition": 9.0, "heavy_metals": 0.2}},
        {"batch_no": "IPA-26-722", "date": "2026-10-12", "values": {"assay": 99.7, "lod": 0.11, "residue_on_ignition": 12.0, "heavy_metals": 0.3}},
        {"batch_no": "IPA-26-749", "date": "2026-11-19", "values": {"assay": 99.7, "lod": 0.12, "residue_on_ignition": 14.0, "heavy_metals": 0.3}},
    ],
}

# Seed quarterly history so Supplier Scorecard tab looks realistic on Day 1
SEED_SUPPLIER_HISTORY: List[Dict[str, Any]] = [
    {"supplier_name": "Deccan Fine Chem Pvt. Ltd. (Taloja MIDC)", "material_name": "Paracetamol API", "date": "2026-10-30", "oos": 0, "oot": 1},
    {"supplier_name": "Deccan Fine Chem Pvt. Ltd. (Taloja MIDC)", "material_name": "Paracetamol API", "date": "2026-11-28", "oos": 0, "oot": 1},
    {"supplier_name": "Sahyadri Excipients Ltd. (Ankleshwar)", "material_name": "MCC PH-102", "date": "2026-10-18", "oos": 0, "oot": 0},
    {"supplier_name": "Sahyadri Excipients Ltd. (Ankleshwar)", "material_name": "MCC PH-102", "date": "2026-11-21", "oos": 0, "oot": 0},
    {"supplier_name": "Konkan Solvents & Chemicals (Mahad MIDC)", "material_name": "IPA Pharma Grade", "date": "2026-10-12", "oos": 0, "oot": 0},
    {"supplier_name": "Konkan Solvents & Chemicals (Mahad MIDC)", "material_name": "IPA Pharma Grade", "date": "2026-11-19", "oos": 1, "oot": 0},
]


DEMO_COA_CASES: Dict[str, Dict[str, Any]] = {
    "paracetamol_vendor_trap": {
        "demo_id": "paracetamol_vendor_trap",
        "title": "Paracetamol API — Vendor Spec Trap (OOS) + Impurity Drift (OOT) + Missing Nitrosamine",
        "subtitle": "LOD 0.68% fails internal NMT 0.50% (vendor claimed Complies), 4-batch impurity OOT drift, and Nitrosamine declaration missing!",
        "spec_id": "paracetamol_api_usp",
        "iqc_bundle": {
            "po_number": "PO-2026-4418",
            "po_qty_kg": 500,
            "received_qty_kg": 500,
            "packing_list_batch": "PARA-26-132",
            "receipt_date": "2026-12-23",
            "sds_storage_temp": "15°C – 25°C Dry Store",
            "sds_hazard_codes": "GHS07 (Irritant) — Dust Mask / Gloves",
            "provided_declarations": ["BSE/TSE-Free", "Elemental Impurities (ICH Q3D)"],
        },
        "coa": {
            "material_name": "Paracetamol BP/USP/IP Micronized",
            "supplier_name": "Deccan Fine Chem Pvt. Ltd. (Taloja MIDC)",
            "batch_no": "PARA-26-132",
            "mfg_date": "2026-12-02",
            "exp_date": "2029-12-01",
            "coa_date": "2026-12-18",
            "pharmacopeia_grade": "USP / IP",
            "tests": [
                {"parameter": "Physical Appearance", "vendor_spec": "White crystalline powder", "result": "White crystalline powder", "unit": "", "vendor_status": "Complies"},
                {"parameter": "Assay (HPLC, dried basis)", "vendor_spec": "98.0% – 102.0%", "result": "99.2%", "unit": "%", "vendor_status": "Complies"},
                {"parameter": "Loss on Drying (LOD)", "vendor_spec": "NMT 1.0%", "result": "0.68%", "unit": "%", "vendor_status": "Complies"},
                {"parameter": "Total Related Substances", "vendor_spec": "NMT 0.25%", "result": "0.18%", "unit": "%", "vendor_status": "Complies"},
                {"parameter": "Heavy Metals (as Pb)", "vendor_spec": "NMT 10 ppm", "result": "4.5 ppm", "unit": "ppm", "vendor_status": "Complies"},
                {"parameter": "Sulphated Ash (ROI)", "vendor_spec": "NMT 0.10%", "result": "0.06%", "unit": "%", "vendor_status": "Complies"},
                {"parameter": "Melting Point", "vendor_spec": "168°C – 172°C", "result": "169.8°C", "unit": "°C", "vendor_status": "Complies"},
            ],
        },
    },
    "mcc_clean_release": {
        "demo_id": "mcc_clean_release",
        "title": "MCC PH-102 Excipient — Full IQC Pass & Ready for SAP Release",
        "subtitle": "All 6 CoA params, 98% Shelf-Life, PO Qty, SDS & BSE/TSE/Halal declarations pass → 21 CFR Part 11 E-Sign & SAP QAVE Ready.",
        "spec_id": "mcc_ph102_excipient",
        "iqc_bundle": {
            "po_number": "PO-2026-4492",
            "po_qty_kg": 1000,
            "received_qty_kg": 1000,
            "packing_list_batch": "MCC-26-489",
            "receipt_date": "2026-12-23",
            "sds_storage_temp": "15°C – 30°C Moisture Protected",
            "sds_hazard_codes": "Non-Hazardous Dust",
            "provided_declarations": ["BSE/TSE-Free", "Halal / Kosher", "Allergen-Free"],
        },
        "coa": {
            "material_name": "Microcrystalline Cellulose PH-102",
            "supplier_name": "Sahyadri Excipients Ltd. (Ankleshwar)",
            "batch_no": "MCC-26-489",
            "mfg_date": "2026-12-05",
            "exp_date": "2029-12-04",
            "coa_date": "2026-12-19",
            "pharmacopeia_grade": "USP-NF / Ph.Eur",
            "tests": [
                {"parameter": "Description", "vendor_spec": "White free-flowing powder", "result": "White free-flowing powder", "unit": "", "vendor_status": "Pass"},
                {"parameter": "Moisture (LOD)", "vendor_spec": "NMT 5.0%", "result": "3.3%", "unit": "%", "vendor_status": "Pass"},
                {"parameter": "pH (10% slurry)", "vendor_spec": "5.5 – 7.0", "result": "6.2", "unit": "", "vendor_status": "Pass"},
                {"parameter": "Heavy Metals", "vendor_spec": "NMT 10 mg/kg", "result": "2.0 mg/kg", "unit": "ppm", "vendor_status": "Pass"},
                {"parameter": "Residue on Ignition", "vendor_spec": "NMT 0.05%", "result": "0.02%", "unit": "%", "vendor_status": "Pass"},
                {"parameter": "TAMC", "vendor_spec": "NMT 100 cfu/g", "result": "15 cfu/g", "unit": "cfu/g", "vendor_status": "Pass"},
            ],
        },
    },
    "ipa_unit_conversion_trap": {
        "demo_id": "ipa_unit_conversion_trap",
        "title": "IPA Pharma Solvent — Unit Conversion (% → ppm) + Short Shelf-Life Trap",
        "subtitle": "Non-Volatile Residue 0.0025% (= 25 ppm > 20 ppm OOS!) AND only 62% shelf life remaining (< 70% policy)!",
        "spec_id": "ipa_pharma_solvent",
        "iqc_bundle": {
            "po_number": "PO-2026-4501",
            "po_qty_kg": 800,
            "received_qty_kg": 800,
            "packing_list_batch": "IPA-26-774",
            "receipt_date": "2026-12-23",
            "sds_storage_temp": "Flammable Store (< 25°C, Grounded Drums)",
            "sds_hazard_codes": "GHS02 Flammable Liquid (H225)",
            "provided_declarations": ["SDS / GHS Flammable (H225)", "Residual Solvents (ICH Q3C)"],
        },
        "coa": {
            "material_name": "Isopropyl Alcohol (IPA) 99.5% Pharma Grade",
            "supplier_name": "Konkan Solvents & Chemicals (Mahad MIDC)",
            "batch_no": "IPA-26-774",
            "mfg_date": "2026-03-15",
            "exp_date": "2028-03-14",
            "coa_date": "2026-12-20",
            "pharmacopeia_grade": "IP / BP",
            "tests": [
                {"parameter": "Appearance", "vendor_spec": "Clear colorless liquid", "result": "Clear colorless liquid", "unit": "", "vendor_status": "Complies"},
                {"parameter": "Assay (GC Purity)", "vendor_spec": "NLT 99.5%", "result": "99.72%", "unit": "%", "vendor_status": "Complies"},
                {"parameter": "Water by Karl Fischer", "vendor_spec": "NMT 0.20%", "result": "0.14%", "unit": "%", "vendor_status": "Complies"},
                {"parameter": "Non-Volatile Residue (ROI)", "vendor_spec": "NMT 0.003%", "result": "0.0025%", "unit": "%", "vendor_status": "Complies"},
                {"parameter": "Heavy Metals", "vendor_spec": "NMT 1 ppm", "result": "0.3 ppm", "unit": "ppm", "vendor_status": "Complies"},
            ],
        },
    },
}
