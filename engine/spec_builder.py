"""Raw Material Specification (RMS) Ingestion & Natural-Language AI Spec Assistant.

Supports:
1. Ingesting buyer RMS files: PDF, Image (PNG/JPG), Word (.docx), Excel (.xlsx), and CSV/TXT
   with zero extra pip dependencies (stdlib zipfile/XML for .docx/.xlsx + pypdfium2/Pillow for PDF/image).
2. Natural-language AI Spec Assistant to create a new RMS or propose edits to an existing RMS.
3. GMP / 21 CFR Part 11 Guardrail: always outputs a Draft Spec + Change Summary for human QA review
   and explicit 'Approve & Save' sign-off (never silently overwrites a controlled spec).
"""

from __future__ import annotations

import csv
import io
import json
import re
import ssl
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional

from PIL import Image

from engine.extractor import CoAExtractor
from engine.verifier import canonicalize_param, parse_numeric_value


RMS_INGEST_PROMPT = """You are SpecGuard AI, a Pharmaceutical & Chemical Quality Assurance Specification Engineer.
Convert the attached buyer Raw Material Specification (RMS) document into structured, machine-verifiable pass/fail rules.

Rules:
1. Extract material_name, spec_code, category ("Pharma API", "Pharma Excipient", "Specialty Chemical", or "Packaging"), cas_number (e.g. "103-90-2" or ""), required_pharmacopeia (array of strings like ["USP", "EP", "IP", "BP"]), min_shelf_life_pct (number, default 75), required_storage_temp, and required_declarations (array of strings like ["BSE/TSE-Free", "Nitrosamine Risk Assessment"]).
2. Extract EVERY test parameter row into `params`:
   - `label`: clean parameter name (e.g. "Assay (on dried basis)", "Loss on Drying (LOD)")
   - `unit`: "%", "ppm", "ppb", "mg/g", "cfu/g", "°C", or ""
   - `min_val`: number or null (e.g. for "NLT 98.5%" -> min_val: 98.5, max_val: null; for "98.5 - 101.0%" -> min_val: 98.5, max_val: 101.0)
   - `max_val`: number or null (e.g. for "NMT 0.50%" -> min_val: null, max_val: 0.50)
   - `expected_text`: string or null for qualitative/text tests (e.g. "white crystalline powder", "clear colorless liquid")
   - `critical`: true for assay/impurities/LOD/heavy metals/microbial, false for appearance/melting range
3. Return ONLY valid JSON (no markdown fences) matching:
{
  "material_name": "",
  "spec_code": "MS-NEW-001",
  "category": "Pharma API",
  "cas_number": "",
  "required_pharmacopeia": ["USP"],
  "min_shelf_life_pct": 75.0,
  "required_storage_temp": "",
  "required_declarations": [],
  "params": [
    {
      "label": "",
      "unit": "",
      "min_val": null,
      "max_val": null,
      "expected_text": null,
      "critical": true
    }
  ]
}"""


RMS_CHAT_PROMPT = """You are SpecGuard AI's GMP Raw Material Specification (RMS) Assistant.
The QA Manager will ask you to either:
(A) Create a brand-new Raw Material Specification (RMS) from scratch (using standard pharmacopeial limits USP/EP/IP/BP when asked), OR
(B) Modify the currently selected Master Specification (tighten/loosen limits, add/remove parameters, update CAS number, pharmacopeia grade, shelf-life %, storage temp, or mandatory declarations).

Rules:
1. Preserve all unchanged fields and parameters from `current_spec` when modifying an existing spec.
2. When creating a new spec from scratch, generate a clean `spec_id` slug and `spec_code` (e.g. "MS-API-101 (Rev 1.0)") and realistic pharmacopeial parameters.
3. Return ONLY valid JSON (no markdown fences) matching:
{
  "reply": "Short plain-English confirmation of what was drafted for QA review.",
  "changes_summary": ["Bullet 1 of what changed/was added", "Bullet 2"],
  "draft_spec": {
    "spec_id": "",
    "material_name": "",
    "spec_code": "",
    "category": "Pharma API",
    "cas_number": "",
    "required_pharmacopeia": ["USP"],
    "min_shelf_life_pct": 75.0,
    "required_storage_temp": "",
    "required_declarations": [],
    "params": [
      {
        "key": "",
        "label": "",
        "unit": "",
        "min_val": null,
        "max_val": null,
        "expected_text": null,
        "critical": true
      }
    ]
  }
}"""


def extract_text_from_docx(blob: bytes) -> str:
    """Extracts paragraphs and tables from a .docx Word file using stdlib zipfile + XML."""
    lines: List[str] = []
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    body = root.find("w:body", ns)
    if body is None:
        return ""
    for child in body:
        tag = child.tag.split("}")[-1]
        if tag == "p":
            txt = "".join(t.text or "" for t in child.findall(".//w:t", ns)).strip()
            if txt:
                lines.append(txt)
        elif tag == "tbl":
            for tr in child.findall(".//w:tr", ns):
                cells = []
                for tc in tr.findall(".//w:tc", ns):
                    ct = " ".join("".join(t.text or "" for t in p.findall(".//w:t", ns)).strip() for p in tc.findall(".//w:p", ns)).strip()
                    cells.append(ct)
                if any(cells):
                    lines.append(" | ".join(cells))
    return "\n".join(lines)


def extract_text_from_xlsx(blob: bytes) -> str:
    """Extracts rows from an .xlsx Excel workbook using stdlib zipfile + XML."""
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        shared: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.findall(".//{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si"):
                shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))

        sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        out_lines: List[str] = []
        ns_uri = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        for sname in sheet_names[:3]:
            sroot = ET.fromstring(zf.read(sname))
            for row in sroot.findall(f".//{ns_uri}row"):
                vals: List[str] = []
                for c in row.findall(f"{ns_uri}c"):
                    ctype = c.attrib.get("t", "")
                    v_el = c.find(f"{ns_uri}v")
                    is_el = c.find(f"{ns_uri}is")
                    val = ""
                    if ctype == "s" and v_el is not None and v_el.text is not None:
                        idx = int(v_el.text)
                        val = shared[idx] if 0 <= idx < len(shared) else v_el.text
                    elif ctype == "inlineStr" and is_el is not None:
                        val = "".join(t.text or "" for t in is_el.iter() if t.tag.endswith("}t"))
                    elif v_el is not None and v_el.text is not None:
                        val = v_el.text
                    vals.append(val.strip())
                if any(vals):
                    out_lines.append(" | ".join(vals))
    return "\n".join(out_lines)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (text or "custom_spec").lower()).strip("_")
    return slug[:48] or "custom_spec"


def normalize_spec_dict(raw: Dict[str, Any], fallback_id: Optional[str] = None) -> Dict[str, Any]:
    """Normalizes any ingested/chat-drafted spec dict to SpecGuard's canonical Master Spec schema."""
    mat = str(raw.get("material_name") or "New Raw Material Spec").strip()
    spec_id = str(raw.get("spec_id") or fallback_id or _slugify(mat)).strip()
    spec_id = _slugify(spec_id)
    spec_code = str(raw.get("spec_code") or f"MS-{spec_id[:8].upper()}-001 (Rev 1.0)").strip()
    category = str(raw.get("category") or "Pharma API").strip()
    cas_no = str(raw.get("cas_number") or "").strip()

    req_pharm = raw.get("required_pharmacopeia") or []
    if isinstance(req_pharm, str):
        req_pharm = [p.strip() for p in re.split(r"[,/|]+", req_pharm) if p.strip()]
    req_pharm = [str(p).strip() for p in req_pharm if str(p).strip()]

    req_decls = raw.get("required_declarations") or []
    if isinstance(req_decls, str):
        req_decls = [d.strip() for d in req_decls.split(",") if d.strip()]
    req_decls = [str(d).strip() for d in req_decls if str(d).strip()]

    try:
        min_sl = float(raw.get("min_shelf_life_pct") if raw.get("min_shelf_life_pct") is not None else 75.0)
    except (TypeError, ValueError):
        min_sl = 75.0

    norm_params: List[Dict[str, Any]] = []
    seen_keys = set()
    for p in (raw.get("params") or []):
        if not isinstance(p, dict):
            continue
        label = str(p.get("label") or p.get("parameter") or "").strip()
        if not label:
            continue
        key = str(p.get("key") or canonicalize_param(label)).strip() or canonicalize_param(label)
        if key in seen_keys:
            key = f"{key}_{len(seen_keys) + 1}"
        seen_keys.add(key)

        min_v = p.get("min_val")
        max_v = p.get("max_val")
        try:
            min_v = float(min_v) if min_v not in (None, "", "null") else None
        except (TypeError, ValueError):
            min_v = None
        try:
            max_v = float(max_v) if max_v not in (None, "", "null") else None
        except (TypeError, ValueError):
            max_v = None

        exp_txt = p.get("expected_text")
        exp_txt = str(exp_txt).strip() if exp_txt not in (None, "", "null") else None

        norm_params.append({
            "key": key,
            "label": label,
            "unit": str(p.get("unit") or "").strip(),
            "min_val": min_v,
            "max_val": max_v,
            "expected_text": exp_txt,
            "pharmacopeia": "/".join(req_pharm) if req_pharm else "Internal",
            "critical": bool(p.get("critical", True)),
        })

    return {
        "spec_id": spec_id,
        "material_name": mat,
        "spec_code": spec_code,
        "category": category,
        "cas_number": cas_no,
        "required_pharmacopeia": req_pharm,
        "min_shelf_life_pct": min_sl,
        "required_storage_temp": str(raw.get("required_storage_temp") or "15°C – 25°C (Dry, Tightly Closed)").strip(),
        "required_declarations": req_decls,
        "params": norm_params,
    }


def _parse_text_spec_fallback(text: str, filename: str) -> Dict[str, Any]:
    """Deterministic fallback parser for CSV/pipe-delimited RMS tables when no LLM key is configured."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    mat_name = re.sub(r"\.[^.]+$", "", filename).replace("_", " ").replace("-", " ").title()
    cas_m = re.search(r"\b(\d{2,7}-\d{2}-\d)\b", text)
    cas_no = cas_m.group(1) if cas_m else ""
    pharms = sorted(set(re.findall(r"\b(USP-NF|USP|Ph\.Eur|EP|BP|IP)\b", text, flags=re.IGNORECASE)))
    params: List[Dict[str, Any]] = []

    for ln in lines:
        if "|" in ln:
            cols = [c.strip() for c in ln.split("|")]
        elif "," in ln:
            cols = next(csv.reader([ln]))
        else:
            continue
        if len(cols) < 2:
            continue
        low0 = cols[0].lower()
        if any(h in low0 for h in ("parameter", "test", "characteristic", "sl.", "sr.")):
            continue
        if low0.startswith("material") and len(cols) >= 2 and cols[1]:
            mat_name = cols[1].strip()
            continue

        label = cols[0].strip()
        spec_cell = " ".join(cols[1:3]).strip()
        min_v, max_v, unit, exp_txt = None, None, "", None

        rng = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|\w+)?\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*(%|ppm|ppb|mg/g|cfu/g|°C)?", spec_cell, flags=re.IGNORECASE)
        nmt = re.search(r"(?:nmt|max|<=|<|not more than)\s*(\d+(?:\.\d+)?)\s*(%|ppm|ppb|mg/g|cfu/g|°C)?", spec_cell, flags=re.IGNORECASE)
        nlt = re.search(r"(?:nlt|min|>=|>|not less than)\s*(\d+(?:\.\d+)?)\s*(%|ppm|ppb|mg/g|cfu/g|°C)?", spec_cell, flags=re.IGNORECASE)

        if rng:
            min_v, max_v = float(rng.group(1)), float(rng.group(2))
            unit = rng.group(3) or ("%" if "%" in spec_cell else ("ppm" if "ppm" in spec_cell.lower() else ""))
        elif nmt:
            max_v = float(nmt.group(1))
            unit = nmt.group(2) or ("%" if "%" in spec_cell else ("ppm" if "ppm" in spec_cell.lower() else ""))
        elif nlt:
            min_v = float(nlt.group(1))
            unit = nlt.group(2) or ("%" if "%" in spec_cell else ("ppm" if "ppm" in spec_cell.lower() else ""))
        else:
            num, u = parse_numeric_value(spec_cell)
            if num is not None and len(cols) >= 4:
                try:
                    min_v = float(cols[1]) if cols[1].strip() not in ("", "—", "-") else None
                    max_v = float(cols[2]) if cols[2].strip() not in ("", "—", "-") else None
                    unit = cols[3].strip()
                except ValueError:
                    exp_txt = spec_cell
            else:
                exp_txt = spec_cell

        if label and (min_v is not None or max_v is not None or exp_txt):
            params.append({
                "label": label,
                "unit": unit,
                "min_val": min_v,
                "max_val": max_v,
                "expected_text": exp_txt,
                "critical": min_v is not None or max_v is not None,
            })

    return normalize_spec_dict({
        "material_name": mat_name,
        "cas_number": cas_no,
        "required_pharmacopeia": [p.upper() for p in pharms] or ["USP"],
        "params": params,
    })


class SpecBuilder:
    """Ingests RMS files (PDF/Image/Word/Excel/CSV) and handles natural-language Spec Assistant chat."""

    def __init__(self, extractor: Optional[CoAExtractor] = None):
        self.extractor = extractor or CoAExtractor()

    def _call_gemini_json(self, parts: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not self.extractor.is_available():
            raise RuntimeError("AI service is not configured.")
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 16384,
                "response_mime_type": "application/json",
            },
        }
        data_bytes = json.dumps(payload).encode("utf-8")
        ssl_ctx = None
        try:
            import certifi
            ssl_ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            pass

        models = [self.extractor.model_name]
        for fb in ("gemini-3-flash-preview", "gemini-3.5-flash", "gemini-3.1-pro-preview"):
            if fb not in models:
                models.append(fb)

        errors: List[str] = []
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.extractor.api_key}"
            req = urllib.request.Request(url, data=data_bytes, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=90, context=ssl_ctx) as resp:
                    resp_json = json.loads(resp.read().decode("utf-8"))
                cands = resp_json.get("candidates") or []
                if not cands:
                    raise ValueError(f"Empty candidates from {model}")
                finish_reason = cands[0].get("finishReason")
                cparts = cands[0].get("content", {}).get("parts", [])
                txt = "\n".join(p.get("text", "") for p in cparts if not p.get("thought") and p.get("text")).strip()
                if txt.startswith("```"):
                    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE).strip()
                parsed = json.loads(txt)
                if isinstance(parsed, dict):
                    return parsed
                raise ValueError(f"Non-object JSON from {model} (finishReason={finish_reason})")
            except Exception as exc:
                errors.append(f"{model}: {exc}")
                continue
        raise RuntimeError(f"RMS AI extraction failed: {' | '.join(errors)}")

    def ingest_document(self, blob: bytes, filename: str) -> Dict[str, Any]:
        fname = (filename or "rms_spec.pdf").lower()
        parts: List[Dict[str, Any]] = [{"text": RMS_INGEST_PROMPT}]
        extracted_text: Optional[str] = None

        if fname.endswith(".docx"):
            extracted_text = extract_text_from_docx(blob)
            parts.append({"text": f"=== Buyer RMS Word Document ({filename}) ===\n{extracted_text[:20000]}"})
        elif fname.endswith(".xlsx"):
            extracted_text = extract_text_from_xlsx(blob)
            parts.append({"text": f"=== Buyer RMS Excel Sheet ({filename}) ===\n{extracted_text[:20000]}"})
        elif fname.endswith((".csv", ".tsv", ".txt")):
            extracted_text = blob.decode("utf-8", errors="replace")
            parts.append({"text": f"=== Buyer RMS Text/CSV ({filename}) ===\n{extracted_text[:20000]}"})
        elif blob[:4] == b"%PDF" or fname.endswith(".pdf"):
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(blob)
            for i in range(min(len(pdf), 4)):
                pg = pdf[i].render(scale=200 / 72).to_pil().convert("RGB")
                parts.append({"text": f"=== Buyer RMS Page {i + 1} ==="})
                parts.append({"inline_data": {"mime_type": "image/jpeg", "data": CoAExtractor._encode_jpeg(pg)}})
        else:
            img = Image.open(io.BytesIO(blob)).convert("RGB")
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": CoAExtractor._encode_jpeg(img)}})

        if self.extractor.is_available():
            raw = self._call_gemini_json(parts)
            return normalize_spec_dict(raw)

        if extracted_text is not None:
            return _parse_text_spec_fallback(extracted_text, filename)

        raise RuntimeError("AI Vision key is required to parse PDF/Image RMS files (CSV/Excel/Word work offline too).")

    def chat_edit_spec(self, instruction: str, current_spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        inst = (instruction or "").strip()
        if not inst:
            raise ValueError("Please enter an instruction to create or modify a specification.")

        if self.extractor.is_available():
            ctx = json.dumps(current_spec, ensure_ascii=False, indent=2) if current_spec else "None (create a brand-new RMS from scratch)"
            parts = [
                {"text": RMS_CHAT_PROMPT},
                {"text": f"=== Current Master Specification ===\n{ctx}"},
                {"text": f"=== QA Manager Instruction ===\n{inst}"},
            ]
            out = self._call_gemini_json(parts)
            draft_raw = out.get("draft_spec") or {}
            fallback_id = current_spec.get("spec_id") if current_spec and not any(w in inst.lower() for w in ("new ", "create ")) else None
            draft = normalize_spec_dict(draft_raw, fallback_id=fallback_id)
            return {
                "reply": str(out.get("reply") or "Draft specification updated for QA review."),
                "changes_summary": [str(x) for x in (out.get("changes_summary") or [])],
                "draft_spec": draft,
                "requires_qa_approval": True,
            }

        # Deterministic offline fallback for quick testing without an API key
        draft = json.loads(json.dumps(current_spec)) if current_spec else normalize_spec_dict({"material_name": inst[:48], "params": []})
        changes: List[str] = []
        cas_m = re.search(r"cas\s*(?:no\.?|number)?\s*[:#]?\s*(\d{2,7}-\d{2}-\d)", inst, flags=re.IGNORECASE)
        if cas_m:
            draft["cas_number"] = cas_m.group(1)
            changes.append(f"Set CAS Number to {cas_m.group(1)}")
        lod_m = re.search(r"(?:lod|loss on drying|moisture).*?(\d+(?:\.\d+)?)\s*%", inst, flags=re.IGNORECASE)
        if lod_m:
            val = float(lod_m.group(1))
            updated = False
            for p in draft.get("params", []):
                if p.get("key") == "lod":
                    p["max_val"] = val
                    updated = True
            if not updated:
                draft.setdefault("params", []).append({"key": "lod", "label": "Loss on Drying (LOD)", "unit": "%", "min_val": None, "max_val": val, "expected_text": None, "critical": True})
            changes.append(f"Set Loss on Drying max to NMT {val}%")
        if not changes:
            changes.append(f"Drafted rule update for: '{inst}'")
        return {
            "reply": "Draft prepared for QA review. Review the table below and click 'Approve & Save Spec' to activate.",
            "changes_summary": changes,
            "draft_spec": normalize_spec_dict(draft, fallback_id=draft.get("spec_id")),
            "requires_qa_approval": True,
        }

