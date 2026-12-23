# SpecGuard AI — Pharma & Chemical Supplier CoA QA Workbench

Automated Supplier Certificate of Analysis (CoA) extraction, deterministic Internal Master Specification OOS/OOT verification, unit normalization (`%` ↔ `ppm`), and ALCOA+ audit-ready QA Release / Quarantine PDF generation.

## Key Capabilities
- **Any-Vendor CoA Extraction:** Upload PDF/image supplier CoAs (Vision-LLM with SHA-256 caching).
- **Vendor Spec Trap Detection:** Verifies results strictly against *your* internal Master Spec (catching when a supplier stamps "Complies" against a looser spec).
- **Out-of-Trend (OOT) Drift Alerts:** Tracks historical batch trends per supplier/material and flags 4-batch directional drift before OOS occurs.
- **End-to-End QA Outputs:** 1-click printable ALCOA+ QA Release / Quarantine PDF (with SHA-256 document hash), CSV/LIMS export, and auto-drafted Supplier Non-Conformance / CAPA notice.

## Deploy on Railway
1. Connect this GitHub repo in Railway (`Dockerfile` is auto-detected).
2. Set environment variable `GEMINI_API_KEY` (optional: `COA_GEMINI_MODEL=gemini-3-flash-preview`).
3. Open your Railway public URL — both live PDF uploads and 3 instant built-in Pharma/Chemical demo cases work out of the box.

