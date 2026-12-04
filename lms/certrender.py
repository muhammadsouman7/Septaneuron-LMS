"""Pure certificate renderer (no Flask, no database).  Used by the app AND by scripts/cert_tool.py,
so the preview you check is exactly what the portal produces.

Layout comes from lms/cert_layout.json. All boxes are [x0, y0, x1, y1] in *template pixels*
(top-left origin, same numbers PowerPoint/Canva/any image viewer shows). They are scaled to the PDF page."""
import io
import json
import os

import qrcode
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

HERE = os.path.dirname(os.path.abspath(__file__))
LAYOUT_PATH = os.path.join(HERE, "cert_layout.json")
_FALLBACK = {"script": "Helvetica-Oblique", "sans": "Helvetica", "sans_bold": "Helvetica-Bold"}


def load_layout(path=LAYOUT_PATH):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save_layout(layout, path=LAYOUT_PATH):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(layout, fh, indent=2, ensure_ascii=False)


def _font(layout, key, base_dir):
    """Register the TTF named in layout['fonts'][key] once; fall back to Helvetica if the file is missing."""
    rel = layout.get("fonts", {}).get(key)
    if rel:
        path = rel if os.path.isabs(rel) else os.path.join(base_dir, rel)
        if os.path.exists(path):
            name = "cert_" + key
            try:
                pdfmetrics.getFont(name)
            except KeyError:
                pdfmetrics.registerFont(TTFont(name, path))
            return name
    return _FALLBACK.get(key, "Helvetica")


def _rgb(hex_color):
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _fit_size(parts, max_w, max_size, min_size=4.0):
    """Largest font size (pt) <= max_size at which all `parts` [(text, font)] fit in max_w."""
    size = max_size
    while size > min_size and sum(pdfmetrics.stringWidth(t, f, size) for t, f in parts) > max_w:
        size -= 0.25
    return size


def _draw_text(c, el, text, layout, base_dir, sx, sy, H, spec=None):
    if not text:
        return
    x0, y0, x1, y1 = el["box"]
    font = _font(layout, el.get("font", "sans"), base_dir)
    parts = [(text, font)]
    prefix = el.get("prefix")                       # e.g. grey "Internship Duration: " before the white dates
    if prefix:
        parts.insert(0, (prefix["text"], _font(layout, prefix.get("font", "sans_bold"), base_dir)))
    box_w, box_h = (x1 - x0) * sx, (y1 - y0) * sy
    max_size = min(el["max_size"] * sy if el.get("max_size") else box_h, box_h * 1.6)
    size = _fit_size(parts, box_w, max_size)
    total = sum(pdfmetrics.stringWidth(t, f, size) for t, f in parts)
    align = el.get("align", "center")
    start = {"center": x0 * sx + (box_w - total) / 2, "left": x0 * sx, "right": x1 * sx - total}[align]
    face = pdfmetrics.getFont(parts[-1][1]).face
    mid = (face.ascent + face.descent) / 2000.0 * size          # centre the line vertically inside the box
    baseline = H - ((y0 + y1) / 2 + el.get("dy", 0)) * sy - mid
    x = start
    for i, (t, f) in enumerate(parts):
        c.setFont(f, size)
        c.setFillColorRGB(*_rgb(prefix["color"] if prefix and i == 0 else el.get("color", "#FFFFFF")))
        c.drawString(x, baseline, t)
        x += pdfmetrics.stringWidth(t, f, size)


def _draw_qr(c, el, url, sx, sy, H):
    x0, y0, x1, y1 = el["box"]
    side = min(x1 - x0, y1 - y0) * min(sx, sy)                   # always square, centred in the box
    left = (x0 + x1) / 2 * sx - side / 2
    top = H - ((y0 + y1) / 2 * sy) - side / 2
    qr = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(url)
    qr.make(fit=True)
    modules = qr.get_matrix()
    pad = side * 0.06                                             # white quiet zone around the code
    c.setFillColorRGB(1, 1, 1)
    c.roundRect(left, top, side, side, side * 0.04, stroke=0, fill=1)
    cell = (side - 2 * pad) / len(modules)
    c.setFillColorRGB(0, 0, 0)
    for r, row in enumerate(modules):                             # vector squares: sharp at any print size
        for k, on in enumerate(row):
            if on:
                c.rect(left + pad + k * cell, top + side - pad - (r + 1) * cell, cell + .15, cell + .15, stroke=0, fill=1)


def _dark_ink(png_bytes, color=(10, 10, 92)):
    """Signatures are stored as white ink (for the old dark design). Recolour the ink navy so it shows on the light template."""
    from PIL import Image
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    out = Image.new("RGBA", img.size, color + (0,))
    out.putalpha(img.getchannel("A"))
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def _draw_image(c, el, png_bytes, sx, sy, H):
    if not png_bytes:
        return
    x0, y0, x1, y1 = el["box"]
    bw, bh = (x1 - x0) * sx, (y1 - y0) * sy
    img = ImageReader(io.BytesIO(_dark_ink(png_bytes)))
    iw, ih = img.getSize()
    k = min(bw / iw, bh / ih)
    w, h = iw * k, ih * k
    c.drawImage(img, x0 * sx + (bw - w) / 2, H - y1 * sy, w, h, mask="auto")   # centred, sitting on the box bottom


def render_pdf(template_path, layout, data, *, base_dir=HERE, left_sig=None, right_sig=None, debug=False):
    """data: name, domain, duration, left_name, left_title, right_name, right_title, code, verify_url."""
    W, H = landscape(A4)
    ref_w, ref_h = layout["ref_size"]
    sx, sy = W / ref_w, H / ref_h
    els = layout["elements"]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle(f"Certificate {data.get('code', '')}")
    if template_path and os.path.exists(template_path):
        c.drawImage(template_path, 0, 0, W, H)
    for key, field in (("name", "name"), ("domain", "domain"), ("duration", "duration"),
                       ("left_name", "left_name"), ("left_title", "left_title"),
                       ("right_name", "right_name"), ("right_title", "right_title")):
        if key in els:
            _draw_text(c, els[key], data.get(field, ""), layout, base_dir, sx, sy, H)
    if "cert_code" in els:
        _draw_text(c, els["cert_code"], data["code"], layout, base_dir, sx, sy, H)
    if "qr" in els:
        _draw_qr(c, els["qr"], data["verify_url"], sx, sy, H)
    if "left_sig" in els:
        _draw_image(c, els["left_sig"], left_sig, sx, sy, H)
    if "right_sig" in els:
        _draw_image(c, els["right_sig"], right_sig, sx, sy, H)
    if debug:                                                     # red boxes + labels so you can see every zone
        c.setLineWidth(.4)
        c.setFont("Helvetica", 5)
        for key, el in els.items():
            x0, y0, x1, y1 = el["box"]
            c.setStrokeColorRGB(1, .2, .2)
            c.setFillColorRGB(1, .4, .4)
            c.rect(x0 * sx, H - y1 * sy, (x1 - x0) * sx, (y1 - y0) * sy, stroke=1, fill=0)
            c.drawString(x0 * sx + 1, H - y0 * sy + 1.5, key)
    c.showPage()
    c.save()
    return buf.getvalue()


def prepare_signature(raw, max_w=700, max_bytes=600_000):
    """Turn an uploaded signature (JPG/PNG, dark ink on white OR transparent) into a trimmed white-ink PNG
    with transparency, so it is readable on the dark certificate. Raises ValueError on bad input."""
    from PIL import Image, ImageOps
    if len(raw) > max_bytes:
        raise ValueError("Signature file is too large (max 600 KB).")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:
        raise ValueError("Upload a PNG or JPG image of the signature.")
    if img.format not in ("PNG", "JPEG"):
        raise ValueError("Upload a PNG or JPG image of the signature.")
    img = img.convert("RGBA")
    if img.getextrema()[3][0] < 250:                              # already has transparency: use its alpha
        alpha = img.getchannel("A")
    else:                                                         # white paper: dark pixels become the ink
        alpha = ImageOps.invert(img.convert("L")).point(lambda v: 0 if v < 40 else min(255, int((v - 40) * 1.4)))
    bbox = alpha.getbbox()
    if not bbox:
        raise ValueError("No signature found in that image.")
    alpha = alpha.crop(bbox)
    if alpha.width > max_w:
        alpha = alpha.resize((max_w, max(1, round(alpha.height * max_w / alpha.width))), Image.LANCZOS)
    out = Image.new("RGBA", alpha.size, (255, 255, 255, 0))
    out.putalpha(alpha)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()

# ------------------------------------------------------------------ recommendation letter
# Boxes are [x0, y0, x1, y1] in pixels of static/assets/recommendation-template.png (1414 x 2000, top-left origin).
LETTER_LAYOUT = {
    "ref_size": [1414, 2000],
    "date": {"box": [80, 352, 760, 402], "font": "sans", "color": "#0A0A5C", "align": "left", "max_size": 32},
    "body": [80, 505, 1334, 1305],
    "sig": {"box": [80, 1385, 380, 1540]},
    "title": {"box": [80, 1548, 380, 1598], "font": "sans_bold", "color": "#0A0A5C", "align": "center", "max_size": 34},
    "code": {"box": [542, 1594, 872, 1630], "font": "sans_bold", "color": "#0A0A5C", "align": "center", "max_size": 26},
    "qr": {"box": [637, 1679, 777, 1819]},
}


def _letter_paragraphs(d):
    name, domain = d["name"], d["domain"]
    period = f"from {d['start']} to {d['end']}" if d.get("start") and d.get("end") else "recently"
    return [
        f"This is to formally certify that <b>{name}</b> has successfully completed an Internship Program at "
        f"Septaneuron as a <b>{domain} Intern</b>, spanning the period {period}.",
        f"During the course of the internship, he/she consistently demonstrated strong technical aptitude and a "
        f"proactive approach to learning. He/She exhibited a solid understanding of <b>{domain}</b> and quickly "
        f"adapted to new tools and technologies. His/Her analytical skills, attention to detail, and "
        f"problem-solving abilities contributed meaningfully to the tasks assigned.",
        "He/She was an enthusiastic team player who collaborated effectively with colleagues and showed a positive "
        "attitude toward feedback and continuous improvement. His/Her commitment, professionalism, and ability to "
        "take initiative were evident throughout the internship.",
        "We believe he/she has great potential and will be a valuable asset to any organization he/she chooses to "
        "work with in the future. We highly recommend him/her for any professional opportunity he/she may pursue.",
    ]


def render_letter(template_path, data, *, sig=None, base_dir=HERE):
    """data: name, domain, start, end, date, title, code (letter code), verify_url."""
    from xml.sax.saxutils import escape
    from reportlab.lib.enums import TA_JUSTIFY
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph

    layout, L = load_layout(), LETTER_LAYOUT
    W, H = A4
    sx, sy = W / L["ref_size"][0], H / L["ref_size"][1]
    reg, bold = _font(layout, "sans", base_dir), _font(layout, "sans_bold", base_dir)
    pdfmetrics.registerFontFamily(reg, normal=reg, bold=bold, italic=reg, boldItalic=bold)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setTitle(f"Recommendation Letter {data.get('code', '')}")
    if template_path and os.path.exists(template_path):
        c.drawImage(template_path, 0, 0, W, H)
    _draw_text(c, L["date"], data.get("date", ""), layout, base_dir, sx, sy, H)
    _draw_text(c, L["title"], data.get("title", ""), layout, base_dir, sx, sy, H)
    _draw_text(c, L["code"], data["code"], layout, base_dir, sx, sy, H)
    _draw_qr(c, L["qr"], data["verify_url"], sx, sy, H)
    _draw_image(c, L["sig"], sig, sx, sy, H)

    safe = {k: escape(str(v or "")) for k, v in data.items()}
    x0, y0, x1, y1 = L["body"]
    bw, bh = (x1 - x0) * sx, (y1 - y0) * sy
    size = 33 * sy
    while True:                                                   # shrink until all paragraphs fit the body box
        style = ParagraphStyle("lb", fontName=reg, fontSize=size, leading=size * 1.6, alignment=TA_JUSTIFY,
                               textColor=_rgb("#1F2340"), spaceAfter=size * 0.8)
        paras = [Paragraph(t, style) for t in _letter_paragraphs(safe)]
        heights = [p.wrap(bw, bh)[1] for p in paras]
        if sum(heights) + style.spaceAfter * (len(paras) - 1) <= bh or size < 8:
            break
        size -= 0.25
    y = H - y0 * sy
    for p, h in zip(paras, heights):
        y -= h
        p.drawOn(c, x0 * sx, y)
        y -= style.spaceAfter
    c.showPage()
    c.save()
    return buf.getvalue()