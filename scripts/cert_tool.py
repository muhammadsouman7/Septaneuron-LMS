"""Certificate layout helper.   Run from the project root (the folder that contains app.py).

  python scripts/cert_tool.py measure [template.png]   drag boxes on the template, saves lms/cert_layout.json
  python scripts/cert_tool.py show    [template.png]   prints every element: x, y, width, height (px and mm)
  python scripts/cert_tool.py preview [template.png]   writes preview.pdf (final look) + preview_boxes.pdf (red zones)

Needs:  pip install pillow reportlab qrcode[pil]      (tkinter ships with Python on Windows/macOS)
"""
import io
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lms"))
import certrender as cr  # noqa: E402

DEFAULT_TEMPLATE = os.path.join(ROOT, "static", "assets", "certificate-template.png")
PAGE_MM_W = 297.0                                   # A4 landscape width

HELP = {
    "name": "Intern name", "domain": "Domain name", "duration": "Internship dates (one line)",
    "left_sig": "CEO signature image", "left_name": "CEO name", "left_title": "CEO designation",
    "right_sig": "Domain admin signature image", "right_name": "Domain admin name", "right_title": "Domain admin designation",
    "qr": "QR code (kept square)", "cert_code": "Certificate ID text",
}


def _template():
    for a in sys.argv[2:]:
        return a
    return DEFAULT_TEMPLATE


def cmd_show():
    layout = cr.load_layout()
    rw, _ = layout["ref_size"]
    mm = PAGE_MM_W / rw
    print(f"template reference size: {layout['ref_size'][0]} x {layout['ref_size'][1]} px  (A4 landscape, 1 px = {mm:.3f} mm)\n")
    print(f"{'element':<12}{'x':>6}{'y':>6}{'width':>7}{'height':>8}   {'size in mm':<14}what")
    for k, el in layout["elements"].items():
        x0, y0, x1, y1 = el["box"]
        w, h = x1 - x0, y1 - y0
        print(f"{k:<12}{x0:>6}{y0:>6}{w:>7}{h:>8}   {w*mm:5.1f}x{h*mm:4.1f} mm  {HELP.get(k, '')}")


def _sample_data():
    code = "SEPT-7K2M-9QXP"
    return dict(name="Muhammad Souman", domain="Web Development", duration="14 December 2026 \u2013 13 February 2027",
                left_name="Anas Waqas", left_title="CEO & Co-founder", right_name="Domain Admin Name",
                right_title="Co-founder", code=code, verify_url=f"https://septaneuron.com/verify/{code}")


def _fake_sig(shift):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (500, 160), "white")
    d = ImageDraw.Draw(im)
    d.line([(20 + i * 4, 90 + 45 * math.sin(i / (5 + shift)) * (1 - i / 130)) for i in range(115)], fill=(20, 20, 60), width=5)
    b = io.BytesIO()
    im.save(b, "JPEG")
    return cr.prepare_signature(b.getvalue())


def cmd_preview():
    tpl = _template()
    layout = cr.load_layout()
    for name, dbg in (("preview.pdf", False), ("preview_boxes.pdf", True)):
        pdf = cr.render_pdf(tpl, layout, _sample_data(), left_sig=_fake_sig(1), right_sig=_fake_sig(3), debug=dbg)
        with open(os.path.join(ROOT, name), "wb") as fh:
            fh.write(pdf)
    print("Written: preview.pdf (final look) and preview_boxes.pdf (red boxes show every zone).")


def cmd_measure():
    import tkinter as tk
    from PIL import Image, ImageTk

    tpl = _template()
    layout = cr.load_layout()
    els = layout["elements"]
    img = Image.open(tpl).convert("RGB")
    iw, ih = img.size
    ow, oh = layout["ref_size"]
    if (iw, ih) != (ow, oh):                         # new template size: rescale existing boxes so nothing jumps
        for el in els.values():
            x0, y0, x1, y1 = el["box"]
            el["box"] = [round(x0 * iw / ow), round(y0 * ih / oh), round(x1 * iw / ow), round(y1 * ih / oh)]
    layout["ref_size"] = [iw, ih]                    # boxes are stored in THIS image's pixels
    root = tk.Tk()
    root.title("Certificate layout: pick an element on the left, then drag a box on the image")
    scale = min(1.0, (root.winfo_screenwidth() - 330) / iw, (root.winfo_screenheight() - 140) / ih)
    photo = ImageTk.PhotoImage(img.resize((int(iw * scale), int(ih * scale)), Image.LANCZOS))

    side = tk.Frame(root)
    side.pack(side="left", fill="y", padx=6, pady=6)
    lb = tk.Listbox(side, width=30, height=len(els), exportselection=False, font=("Consolas", 10))
    for k in els:
        lb.insert("end", k)
    lb.selection_set(0)
    lb.pack(fill="x")
    info = tk.Label(side, text="", justify="left", anchor="w", font=("Consolas", 10), wraplength=260)
    info.pack(fill="x", pady=8)
    status = tk.Label(side, text="", fg="#0a7", anchor="w")
    status.pack(fill="x")

    cv = tk.Canvas(root, width=photo.width(), height=photo.height(), highlightthickness=0, cursor="crosshair")
    cv.pack(side="left", padx=6, pady=6)
    cv.create_image(0, 0, image=photo, anchor="nw")
    state = {"start": None, "rect": None}

    def to_px(v):
        return int(round(v / scale))

    def current():
        return lb.get(lb.curselection()[0]) if lb.curselection() else None

    def describe():
        k = current()
        if not k:
            return
        x0, y0, x1, y1 = els[k]["box"]
        mm = PAGE_MM_W / iw
        info.config(text=f"{HELP.get(k, k)}\n\nx={x0}  y={y0}\nwidth={x1 - x0}  height={y1 - y0}\n= {(x1 - x0) * mm:.1f} x {(y1 - y0) * mm:.1f} mm")

    def redraw():
        cv.delete("box")
        for k, el in els.items():
            x0, y0, x1, y1 = [v * scale for v in el["box"]]
            sel = k == current()
            cv.create_rectangle(x0, y0, x1, y1, outline="#ff3355" if sel else "#ffd400", width=2 if sel else 1, tags="box")
            cv.create_text(x0 + 2, y0 - 1, text=k, anchor="sw", fill="#ff3355" if sel else "#ffd400", font=("Consolas", 8), tags="box")
        describe()

    def press(e):
        state["start"] = (e.x, e.y)

    def drag(e):
        if not state["start"]:
            return
        if state["rect"]:
            cv.delete(state["rect"])
        sx_, sy_ = state["start"]
        state["rect"] = cv.create_rectangle(sx_, sy_, e.x, e.y, outline="#00ffcc", width=2, dash=(4, 2))
        info.config(text=f"x={to_px(min(sx_, e.x))}  y={to_px(min(sy_, e.y))}\nwidth={to_px(abs(e.x - sx_))}  height={to_px(abs(e.y - sy_))}")

    def release(e):
        if not state["start"]:
            return
        sx_, sy_ = state["start"]
        state["start"] = None
        if state["rect"]:
            cv.delete(state["rect"])
            state["rect"] = None
        x0, x1 = sorted((to_px(sx_), to_px(e.x)))
        y0, y1 = sorted((to_px(sy_), to_px(e.y)))
        if x1 - x0 < 4 or y1 - y0 < 4:
            return
        els[current()]["box"] = [max(0, x0), max(0, y0), min(iw, x1), min(ih, y1)]
        cr.save_layout(layout)
        status.config(text=f"Saved {current()}")
        redraw()

    def motion(e):
        root.title(f"cursor: x={to_px(e.x)}  y={to_px(e.y)}   (template pixels)")

    cv.bind("<ButtonPress-1>", press)
    cv.bind("<B1-Motion>", drag)
    cv.bind("<ButtonRelease-1>", release)
    cv.bind("<Motion>", motion)
    lb.bind("<<ListboxSelect>>", lambda _e: redraw())
    redraw()
    root.mainloop()


if __name__ == "__main__":
    cmds = {"measure": cmd_measure, "show": cmd_show, "preview": cmd_preview}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        print(__doc__)
        sys.exit(1)
    cmds[sys.argv[1]]()
