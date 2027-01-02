"""Vision-LLM Supplier CoA PDF/Image Extractor (Zero external SDK dependencies)."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional
from PIL import Image


COA_SYSTEM_PROMPT = """You are SpecGuard AI, a GxP-calibrated Pharmaceutical & Chemical Certificate of Analysis (CoA) extraction engine.
Extract ALL metadata and EVERY SINGLE test parameter row from the attached Supplier CoA image(s) with forensic accuracy.

Rules:
1. Extract exact strings and numbers — NEVER invent values or round off decimal places.
2. Preserve exact units (`%`, `% w/w`, `ppm`, `mg/kg`, `cfu/g`, `°C`).
3. For each test row, capture:
   - `parameter`: exact test name as printed on CoA (e.g. "Loss on Drying", "Assay (HPLC)", "Heavy Metals (as Pb)", "Total Impurities")
   - `vendor_spec`: the specification/limit printed on the supplier's CoA (e.g. "NMT 1.0%", "98.0% - 102.0%")
   - `result`: the actual measured test result (e.g. "0.68%", "99.4%", "< 5 ppm", "White crystalline powder")
   - `unit`: extracted unit if applicable (`%`, `ppm`, `mg/kg`, `cfu/g`, `°C`, or `""`)
   - `vendor_status`: what the supplier printed ("Complies", "Pass", "Conforms", etc.)
4. Return ONLY valid JSON matching this exact schema (no markdown fences):
{
  "material_name": "",
  "supplier_name": "",
  "batch_no": "",
  "mfg_date": "",
  "exp_date": "",
  "coa_date": "",
  "pharmacopeia_grade": "",
  "tests": [
    {
      "parameter": "",
      "vendor_spec": "",
      "result": "",
      "unit": "",
      "vendor_status": ""
    }
  ]
}"""


class CoAExtractor:
    """Extracts structured CoA JSON from PDF/image scans using Gemini Vision REST API."""

    def __init__(self, api_key: Optional[str] = None, model_name: Optional[str] = None):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not self.api_key:
            # Check local .env and sibling 01_lipisetu/.env for convenience
            here = Path(__file__).resolve()
            candidates = [
                here.parents[1] / ".env",
                here.parents[3] / "01_lipisetu" / ".env",
            ]
            for env_path in candidates:
                if env_path.is_file():
                    try:
                        for line in env_path.read_text(encoding="utf-8").splitlines():
                            line = line.strip()
                            if line and not line.startswith("#") and "=" in line:
                                k, v = line.split("=", 1)
                                if k.strip() in ("GEMINI_API_KEY", "GOOGLE_API_KEY") and v.strip():
                                    self.api_key = v.strip().strip("'\"")
                                    break
                    except Exception:
                        pass
                if self.api_key:
                    break
        self.model_name = (
            model_name
            or os.environ.get("COA_GEMINI_MODEL")
            or "gemini-3-flash-preview"
        ).strip().strip("'\"")

    def is_available(self) -> bool:
        return bool(self.api_key and len(self.api_key) > 5)

    @staticmethod
    def _encode_jpeg(img: Image.Image, max_dim: int = 2000) -> str:
        rgb = img.convert("RGB")
        if max(rgb.size) > max_dim:
            rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=92)
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def extract(self, pages: List[Image.Image]) -> Dict[str, Any]:
        if not self.is_available():
            raise RuntimeError("GEMINI_API_KEY is not configured. Set GEMINI_API_KEY or use one of the built-in Demo CoA cases.")

        parts: List[Dict[str, Any]] = [{"text": COA_SYSTEM_PROMPT}]
        for idx, pg in enumerate(pages[:4], start=1):
            parts.append({"text": f"=== Supplier CoA Page {idx} ==="})
            parts.append({
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": self._encode_jpeg(pg),
                }
            })

        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": 0.0,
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

        models = [self.model_name]
        for fb in ("gemini-3-flash-preview", "gemini-3.5-flash", "gemini-3.1-pro-preview"):
            if fb not in models:
                models.append(fb)

        errors: List[str] = []
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
            req = urllib.request.Request(
                url,
                data=data_bytes,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=90, context=ssl_ctx) as resp:
                    resp_json = json.loads(resp.read().decode("utf-8"))
                cands = resp_json.get("candidates") or []
                if not cands:
                    raise ValueError(f"No candidates from {model}")
                cparts = cands[0].get("content", {}).get("parts", [])
                txt = "\n".join(p.get("text", "") for p in cparts if not p.get("thought") and p.get("text")).strip()
                if txt.startswith("```"):
                    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE).strip()
                parsed = json.loads(txt)
                if isinstance(parsed, dict):
                    return parsed
            except Exception as exc:
                errors.append(f"{model}: {exc}")
                continue
        raise RuntimeError(f"CoA extraction failed ({'; '.join(errors)})")

