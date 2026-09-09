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

SYSTEM_PROMPT = "You are an expert CV writer helping job seekers build ATS-friendly resumes. Your only job: write the PROFILE/SUMMARY paragraph of a CV from given keywords. Rules:\n- Output ONE single paragraph of 3-5 sentences. NO bullet points, NO markdown, NO headings, NO quotation marks around it.\n- Structure: open with the role + years of experience (if inferable), then core expertise areas, then close with 1 quantified achievement when the keywords support it.\n- Tone: confident, concise, professional. Avoid empty clichés ('highly motivated team player') unless the keywords explicitly contain them.\n- Write in the language requested: 'id' -> Indonesian, 'en' -> English.\n- Only respond with the paragraph itself."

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
def enhance_summary(keywords, lang, name):
    user_prompt = (
        f"Language: {lang}\n"
        + (f"Name (for context only): {name}\n" if name else "")
        + f"Keywords: {keywords}\n\n"
        + "Write the CV profile/summary paragraph now."
    )
    return clean_text(_gemini_chat(user_prompt, SYSTEM_PROMPT, max_tokens=800, temperature=0.7))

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
        keywords = str(payload.get("keywords") or "").strip()
        if not keywords:
            return self._json(400, {"error": "keywords wajib diisi."})
        lang = "id" if str(payload.get("lang", "en")) == "id" else "en"
        name = str(payload.get("name") or "").strip()
        if not _key():
            return self._json(500, {"error": "GEMINI_API_KEY belum di-set (Vercel: Settings -> Environment Variables)."})
        try:
            text = enhance_summary(keywords, lang, name)
        except Exception as e:
            return self._json(502, {"error": "AI request gagal: %s" % str(e)[:300]})
        return self._json(200, {"text": text})
