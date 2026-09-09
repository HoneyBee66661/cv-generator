#!/usr/bin/env python3
"""CV Generator server — static files + AI endpoints + DOCX export.

Endpoints:
  GET  /                 static files (index.html etc.)
  POST /api/enhance      {keywords, lang, name} -> {"text": summary}
  POST /api/grammar      {lang, fields:{key:text}} -> {"fields":{key:fixed}}
  POST /api/export-docx  {<cv data>} -> .docx binary

AI backend: Google Gemini REST API (free tier), key from ~/.hermes/.env
(GEMINI_API_KEY). Model chain with automatic fallback (2.5-series is
deprecated for new accounts; 3.x flash required — verified 2026-09):
gemini-3.5-flash -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite
Thinking models need thinkingConfig.thinkingBudget=0 or output gets cut.

DOCX is built by hand (zipfile + OOXML, stdlib only — no python-docx dep).

Run:  python3 server.py   (port 8000, bind 0.0.0.0)
"""
import base64
import http.server
import io
import json
import os
import re
import socketserver
import urllib.error
import urllib.request
import zipfile
from xml.sax.saxutils import escape as xesc

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("CVGEN_PORT", "8000"))
HERMES_ENV = os.path.expanduser("~/.hermes/.env")

GEMINI_MODELS = ["gemini-3.5-flash", "gemini-3.1-flash-lite"]
GEMINI_KEY = ""

SECTION_HEADINGS = {
    "en": {"profile": "PROFIL", "exp": "WORKING EXPERIENCE", "edu": "EDUCATION",
           "cert": "CERTIFICATE", "skill": "SKILL"},
    "id": {"profile": "PROFIL", "exp": "PENGALAMAN KERJA", "edu": "PENDIDIKAN",
           "cert": "SERTIFIKAT", "skill": "KEAHLIAN"},
}

SYSTEM_PROMPT = (
    "You are an expert CV writer helping job seekers build ATS-friendly resumes. "
    "Your only job: write the PROFILE/SUMMARY paragraph of a CV from given keywords. Rules:\n"
    "- Output ONE single paragraph of 3-5 sentences. NO bullet points, NO markdown, NO headings, NO quotation marks around it.\n"
    "- Structure: open with the role + years of experience (if inferable), then core expertise areas, "
    "then close with 1 quantified achievement when the keywords support it.\n"
    "- Tone: confident, concise, professional. Avoid empty clichés ('highly motivated team player') unless the keywords explicitly contain them.\n"
    "- Write in the language requested: 'id' -> Indonesian, 'en' -> English.\n"
    "- Only respond with the paragraph itself."
)

GRAMMAR_PROMPT = (
    "You are a meticulous proofreader for CV/resume text. Fix grammar, spelling, punctuation, "
    "and capitalization errors in the provided text fields. Rules:\n"
    "- Keep the meaning, facts, numbers, dates, acronyms (SAP, BPJS, HRIS, UU, PT, etc.), company names, "
    "and proper nouns EXACTLY as they are.\n"
    "- Do NOT invent, add, or remove information. Do not rewrite the style — only correct errors.\n"
    "- For experience bullets keep each bullet as its own line/sentence; do not merge or split bullets.\n"
    "- Language: write in the requested language ('id' = Indonesian, 'en' = English).\n"
    "- Respond with ONLY a valid JSON object mapping each input key to its corrected text. No markdown, no extra words."
)


def load_env(path):
    try:
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


def get_gemini_key():
    load_env(HERMES_ENV)
    return os.environ.get("GEMINI_API_KEY", "").strip()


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
               + model + ":generateContent?key=" + GEMINI_KEY)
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


# --------------------------------------------------------------------------
# DOCX builder (stdlib-only OOXML)
# --------------------------------------------------------------------------

def _xml(tag, inner="", attrs=""):
    return f"<{tag}{attrs}>{inner}</{tag}>"


def _run(text, bold=False, italic=False, size=20, color=None):
    props = []
    if bold:
        props.append("<w:b/>")
    if italic:
        props.append("<w:i/>")
    props.append(f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
    if color:
        props.append(f'<w:color w:val="{color}"/>')
    rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{xesc(text)}</w:t></w:r>'


def _para(runs, style=None, tab_right=None, indent=None, spacing=None):
    """runs: list of XML run strings or str. style: dict of pPr extras."""
    ppr_parts = []
    if tab_right is not None:
        ppr_parts.append(f'<w:tabs><w:tab w:val="right" w:pos="{tab_right}"/></w:tabs>')
    if indent:
        ppr_parts.append(f'<w:ind w:left="{indent}" w:hanging="{indent}"/>')
    sp = spacing or {"before": 40, "after": 80, "line": 264, "lineRule": "auto"}
    ppr_parts.append('<w:spacing w:before="%d" w:after="%d" w:line="%d" w:lineRule="%s"/>'
                     % (sp.get("before", 0), sp.get("after", 80), sp.get("line", 240),
                        sp.get("lineRule", "auto")))
    if style:
        for k, v in style.items():
            if k == "border_bottom":
                ppr_parts.append('<w:pBdr><w:bottom w:val="single" w:sz="8" w:space="2" '
                                 f'w:color="{v}"/></w:pBdr>')
            elif k == "keep_next":
                ppr_parts.append("<w:keepNext/>")
    ppr = f"<w:pPr>{''.join(ppr_parts)}</w:pPr>" if ppr_parts else ""
    runs_xml = "".join(r if r.startswith("<w:r") else _run(r) for r in runs)
    return f"<w:p>{ppr}{runs_xml}</w:p>"


def _section_heading(text, spacing_after=140):
    return _para([_run(text, bold=True, size=22)],
                 style={"border_bottom": "000000"},
                 spacing={"before": 200, "after": spacing_after})


def _bullet(text, size=20):
    return _para([_run("•  ", size=size), _run(text, size=size)],
                 indent=340,
                 spacing={"before": 0, "after": 60})


def _image_drawing(data_url, cx, cy, rid):
    """Build w:drawing XML for an inline picture."""
    return (
        '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        '<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        '<wp:docPr id="1" name="Foto"/>'
        '<wp:cNvGraphicFramePr/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:nvPicPr><pic:cNvPr id="0" name="foto.jpg"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:embed="' + rid + '"/>'
        '<a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/>'
        f'<a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        '</pic:spPr></pic:pic></a:graphicData></a:graphic>'
        '</wp:inline></w:drawing></w:r>'
    )


def build_docx_bytes(data):
    """Return bytes of a .docx built from CV data (mirrors the HTML CV layout)."""
    lang = data.get("lang", "en")
    S = SECTION_HEADINGS.get(lang, SECTION_HEADINGS["en"])

    # --- optional photo ---
    media_bytes, rels_extra, header_table = None, "", ""
    photo = str(data.get("photo") or "")
    if photo.startswith("data:image"):
        try:
            media_bytes = base64.b64decode(photo.split(",", 1)[1])
        except Exception:
            media_bytes = None
    if media_bytes:
        rels_extra = ('<Relationship Id="rIdImg1" '
                      'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                      'Target="media/image1.jpeg"/>')
        # photo shown ~ 26mm x 32mm (in EMU)
        cx, cy = 936000, 1152000
        cell_left = ('<w:tc><w:tcPr><w:tcW w:w="2200" w:type="dxa"/>'
                     '<w:tcMar><w:top w:w="0" w:type="dxa"/><w:start w:w="0" w:type="dxa"/>'
                     '<w:bottom w:w="0" w:type="dxa"/><w:end w:w="200" w:type="dxa"/></w:tcMar>'
                     '<w:vAlign w:val="top"/></w:tcPr>'
                     + _para([_image_drawing(photo, cx, cy, "rIdImg1")], spacing={"after": 0})
                     + "</w:tc>")
        cell_right_open = ('<w:tc><w:tcPr><w:tcW w:w="9700" w:type="dxa"/>'
                           '<w:vAlign w:val="center"/></w:tcPr>')
        header_table = (
            '<w:tbl><w:tblPr><w:tblW w:w="11900" w:type="dxa"/>'
            '<w:tblLayout w:type="fixed"/><w:tblCellMar>'
            '<w:top w:w="0" w:type="dxa"/><w:left w:w="0" w:type="dxa"/>'
            '<w:bottom w:w="0" w:type="dxa"/><w:right w:w="0" w:type="dxa"/></w:tblCellMar>'
            '</w:tblPr><w:tblGrid><w:gridCol w:w="2400"/><w:gridCol w:w="9500"/></w:tblGrid>'
            "<w:tr>" + cell_left + cell_right_open
        )

    # --- body parts ---
    body = []

    # header
    name = data.get("name") or ""
    contact_lines = []
    if data.get("address"):
        contact_lines.append((_run("Address", bold=True, size=20) + _run(" : ", size=20)
                              + _run(str(data["address"]), size=20)))
    if data.get("phone"):
        contact_lines.append((_run("Phone/HP", bold=True, size=20) + _run(" : ", size=20)
                              + _run(str(data["phone"]), size=20)))
    if data.get("email"):
        contact_lines.append((_run("Email", bold=True, size=20) + _run(" : ", size=20)
                              + _run(str(data["email"]), size=20)))
    if data.get("web"):
        contact_lines.append((_run("Web", bold=True, size=20) + _run(" : ", size=20)
                              + _run(str(data["web"]), size=20)))

    if header_table:
        info = [_para([_run(name, bold=True, size=36)], spacing={"after": 60})]
        info += [_para([r], spacing={"before": 0, "after": 20}) for r in contact_lines]
        body.append(header_table + "".join(info) + "</w:tc></w:tr></w:tbl>")
    else:
        body.append(_para([_run(name, bold=True, size=36)], spacing={"after": 100}))
        for r in contact_lines:
            body.append(_para([r], spacing={"before": 0, "after": 20}))

    # profile
    if str(data.get("summary") or "").strip():
        body.append(_section_heading(S["profile"]))
        body.append(_para([_run(str(data["summary"]).strip(), size=21)],
                          spacing={"after": 100, "line": 276, "lineRule": "auto"}))

    # experience
    exps = data.get("experiences") or []
    if exps:
        body.append(_section_heading(S["exp"]))
        right_tab = 9800
        for x in exps:
            runs = []
            if str(x.get("company") or "").strip():
                runs.append(_run(str(x["company"]).strip(), bold=True, size=22))
            body.append(_para(runs, style={"keep_next": True}, spacing={"before": 120, "after": 40}))
            ind_line = " ".join(p for p in (str(x.get("industry") or "").strip(),
                                            ("with " + str(x["size"]).strip()) if str(x.get("size") or "").strip() else "")
                                if p)
            if ind_line:
                body.append(_para([_run(ind_line, italic=True, size=19, color="555555")],
                                  spacing={"after": 40}))
            pos = str(x.get("position") or "").strip()
            dates = " – ".join(p for p in (str(x.get("start") or "").strip(),
                                           str(x.get("end") or "").strip()) if p)
            role_runs = [_run(pos, bold=True, size=21)]
            if dates:
                role_runs += ['<w:r><w:tab/></w:r>', _run(dates, size=20)]
            body.append(_para(role_runs, tab_right=right_tab, spacing={"after": 60}))
            for b in str(x.get("bullets") or "").split("\n"):
                b = b.strip()
                if b:
                    body.append(_bullet(b))

    # education
    edus = data.get("educations") or []
    if edus:
        body.append(_section_heading(S["edu"]))
        for x in edus:
            inst = str(x.get("institution") or "").strip()
            major = str(x.get("major") or "").strip()
            year = str(x.get("year") or "").strip()
            detail = ", ".join(p for p in (major, year) if p)
            runs = [_run(inst, bold=True, size=21)]
            if detail:
                runs += ['<w:r><w:tab/></w:r>', _run(detail, size=20)]
            body.append(_para(runs, tab_right=right_tab, spacing={"after": 60}))

    # certificates
    certs = data.get("certificates") or []
    if certs:
        body.append(_section_heading(S["cert"]))
        for x in certs:
            nm = str(x.get("name") or "").strip()
            yr = str(x.get("year") or "").strip()
            runs = [_run(nm, bold=True, size=21)]
            if yr:
                runs += ['<w:r><w:tab/></w:r>', _run(yr, size=20)]
            body.append(_para(runs, tab_right=right_tab, spacing={"after": 60}))

    # skills
    skills = data.get("skills") or []
    if skills:
        body.append(_section_heading(S["skill"]))
        for x in skills:
            nm = str(x.get("name") or "").strip()
            if not nm:
                continue
            lvl = str(x.get("level") or "").strip()
            label = nm + (f" ({lvl})" if lvl else "")
            body.append(_bullet(label))

    # section properties (A4, margins 1.5cm)
    sect = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="850" w:right="850" w:bottom="850" w:left="850" '
            'w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>')

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<w:body>' + "".join(body) + sect + '</w:body></w:document>'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + ('<Default Extension="jpeg" ContentType="image/jpeg"/>' if media_bytes else "")
        + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        '</Types>'
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        '</Relationships>'
    )

    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        + rels_extra
        + '</Relationships>'
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri"/>'
        '<w:sz w:val="20"/><w:szCs w:val="20"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:spacing w:after="80" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
        '</w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/></w:style></w:styles>'
    )

    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<dc:title>Curriculum Vitae</dc:title><dc:creator>CV Generator</dc:creator>'
        '</cp:coreProperties>'
    )
    app_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<Application>CV Generator</Application></Properties>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        z.writestr("word/document.xml", document_xml)
        z.writestr("word/styles.xml", styles_xml)
        z.writestr("docProps/core.xml", core_xml)
        z.writestr("docProps/app.xml", app_xml)
        if media_bytes:
            z.writestr("word/media/image1.jpeg", media_bytes)
    return buf.getvalue()


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------

class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def do_POST(self):
        path = self.path.rstrip("/")
        if path == "/api/enhance":
            return self._handle_enhance()
        if path == "/api/grammar":
            return self._handle_grammar()
        if path == "/api/export-docx":
            return self._handle_export_docx()
        return self._json(404, {"error": "Unknown endpoint."})

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) or b"{}"
        return json.loads(raw.decode("utf-8", "replace"))

    def _handle_enhance(self):
        try:
            payload = self._read_json()
        except Exception:
            return self._json(400, {"error": "Body must be valid JSON."})
        keywords = str(payload.get("keywords") or "").strip()
        lang = "id" if str(payload.get("lang", "en")) == "id" else "en"
        name = str(payload.get("name") or "").strip()
        if not keywords:
            return self._json(400, {"error": "keywords wajib diisi."})
        if not GEMINI_KEY:
            return self._json(500, {"error": "GEMINI_API_KEY tidak ditemukan di ~/.hermes/.env"})
        try:
            text = enhance_summary(keywords, lang, name)
            return self._json(200, {"text": text})
        except Exception as ex:
            return self._json(502, {"error": str(ex)})

    def _handle_grammar(self):
        try:
            payload = self._read_json()
        except Exception:
            return self._json(400, {"error": "Body must be valid JSON."})
        fields = payload.get("fields")
        if not isinstance(fields, dict) or not fields:
            return self._json(400, {"error": "fields wajib berupa objek {key: teks}."})
        if not GEMINI_KEY:
            return self._json(500, {"error": "GEMINI_API_KEY tidak ditemukan di ~/.hermes/.env"})
        lang = "id" if str(payload.get("lang", "en")) == "id" else "en"
        try:
            fixed = grammar_correct(fields, lang)
            return self._json(200, {"fields": fixed})
        except Exception as ex:
            return self._json(502, {"error": str(ex)})

    def _handle_export_docx(self):
        try:
            payload = self._read_json()
        except Exception:
            return self._json(400, {"error": "Body must be valid JSON."})
        try:
            blob = build_docx_bytes(payload)
        except Exception as ex:
            return self._json(500, {"error": "Gagal generate docx: %s" % ex})
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(payload.get("name") or "CV")) or "CV"
        self.send_response(200)
        self.send_header("Content-Type",
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.send_header("Content-Disposition",
                         f'attachment; filename="CV_{safe_name}.docx"')
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(blob)
        self.log_message("DOCX export OK name=%s bytes=%d", safe_name, len(blob))

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/"):
            try:
                msg = fmt % args if args else fmt
            except Exception:
                msg = fmt
            print("[%s] %s" % (self.address_string(), msg), flush=True)


if __name__ == "__main__":
    GEMINI_KEY = get_gemini_key()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    httpd = socketserver.ThreadingTCPServer(("0.0.0.0", PORT), Handler)
    print(f"CV Generator on http://0.0.0.0:{PORT} | Gemini key: "
          f"{'OK' if GEMINI_KEY else 'MISSING (cek ~/.hermes/.env)'}", flush=True)
    httpd.serve_forever()
