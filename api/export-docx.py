"""Vercel Python Function (file-based, /api). DOCX export — pure stdlib, no AI key needed."""
import base64
import io
import json
import os
import zipfile
from http.server import BaseHTTPRequestHandler
from xml.sax.saxutils import escape as xesc

SECTION_HEADINGS = {'en': {'profile': 'PROFIL', 'exp': 'WORKING EXPERIENCE', 'edu': 'EDUCATION', 'cert': 'CERTIFICATE', 'skill': 'SKILL'}, 'id': {'profile': 'PROFIL', 'exp': 'PENGALAMAN KERJA', 'edu': 'PENDIDIKAN', 'cert': 'SERTIFIKAT', 'skill': 'KEAHLIAN'}}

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
            data = self._read_json()
        except Exception:
            return self._json(400, {"error": "Body must be valid JSON."})
        try:
            doc = build_docx_bytes(data)
        except Exception as e:
            return self._json(500, {"error": "Gagal membuat DOCX: %s" % str(e)[:300]})
        self.send_response(200)
        self.send_header("Content-Type",
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.send_header("Content-Disposition", 'attachment; filename="CV.docx"')
        self.send_header("Content-Length", str(len(doc)))
        self.end_headers()
        self.wfile.write(doc)
