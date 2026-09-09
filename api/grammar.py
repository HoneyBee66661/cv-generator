"""Vercel Python Function (file-based, /api). Generated from server.py — keep in sync manually."""
import json
import os
import re
import urllib.error
import urllib.request

GEMINI_MODELS = ["gemini-3.5-flash", "gemini-3.1-flash-lite"]

def _key():
    return os.environ.get("GEMINI_API_KEY", "").strip()
from http.server import BaseHTTPRequestHandler

GRAMMAR_PROMPT = "You are a meticulous proofreader for CV/resume text. Fix grammar, spelling, punctuation, and capitalization errors in the provided text fields. Rules:\n- Keep the meaning, facts, numbers, dates, acronyms (SAP, BPJS, HRIS, UU, PT, etc.), company names, and proper nouns EXACTLY as they are.\n- Do NOT invent, add, or remove information. Do not rewrite the style — only correct errors.\n- For experience bullets keep each bullet as its own line/sentence; do not merge or split bullets.\n- Language: write in the requested language ('id' = Indonesian, 'en' = English).\n- Respond with ONLY a valid JSON object mapping each input key to its corrected text. No markdown, no extra words."

def clean_text(text):
    text = text.strip()
    text = re.sub(r"^[\s*•\-]+", "", text)
    text = text.strip("\"'“”")
    text = re.sub(r"\s*\n+\s*", " ", text)
    return text.strip()

def _gemini_chat(user_prompt, system_prompt, max_tokens=800, temperature=0.4):
    """Call Gemini with model fallback chain. Returns raw text."""
    last_err = "unknown error"
    for model in GEMINI_MODELS:
        url = ("https://generativelanguage.googleapis.com/v1beta/models/"
               + model + ":generateContent?key=" + _key())
        body = json.dumps({
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": temperature, "topP": 0.95,
                "maxOutputTokens": max_tokens,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }).encode("utf-8")
        req = urllib.request.Request(url, data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.load(resp)
            parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts
                           if p.get("text") and not p.get("thought")).strip()
            if text:
                return text
            last_err = model + ": empty response"
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = " " + e.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            last_err = model + ": HTTP " + str(e.code) + detail
        except Exception as e:  # noqa: BLE001
            last_err = model + ": " + str(e)
    raise RuntimeError(last_err)
def extract_json(text):
    """Robustly pull the first JSON object out of an LLM reply."""
    text = re.sub(r"```(?:json)?", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1])

def grammar_correct(fields, lang):
    """fields: dict key->text. Returns dict of corrected values (only keys with changes)."""
    payload = {k: v for k, v in fields.items() if str(v or "").strip()}
    if not payload:
        return {}
    user_prompt = (
        f"Language: {lang}\n"
        "Text fields to correct (JSON):\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n\nReturn corrected JSON now."
    )
    raw = _gemini_chat(user_prompt, GRAMMAR_PROMPT, max_tokens=1500, temperature=0.2)
    fixed = extract_json(raw)
    out = {}
    for k, v in fixed.items():
        if k in payload and isinstance(v, str) and v.strip():
            if v.strip() != str(payload[k]).strip():
                out[k] = v.strip()
    return out

class handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep logs quiet
        pass

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            raise ValueError("Body must be valid JSON.")
        raw = self.rfile.read(n) or b"{}"
        return json.loads(raw.decode("utf-8", "replace"))

    def do_POST(self):
        try:
            payload = self._read_json()
        except Exception:
            return self._json(400, {"error": "Body must be valid JSON."})
        lang = "id" if str(payload.get("lang", "en")) == "id" else "en"
        fields = payload.get("fields")
        if not isinstance(fields, dict) or not fields:
            return self._json(400, {"error": "fields wajib berupa objek JSON."})
        if not _key():
            return self._json(500, {"error": "GEMINI_API_KEY belum di-set (Vercel: Settings -> Environment Variables)."})
        try:
            fixed = grammar_correct(fields, lang)
        except Exception as e:
            return self._json(502, {"error": "AI request gagal: %s" % str(e)[:300]})
        return self._json(200, {"fields": fixed})
