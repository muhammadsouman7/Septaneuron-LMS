"""Certificates: issue (admin), download (intern/admin), signatures, public verification page."""
import io
import os
import secrets
import uuid
from datetime import date

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for

from . import bp, certrender, supa
from .admin_routes import _domains_for, interns_in, require_domain, scope_domain
from .auth import admin_domain_ids, admin_required, current_user, login_required, super_required

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"            # no 0/O/1/I, so codes are easy to read out
SIGNER_TITLE = "HR Manager"            # signature ke neeche ye likha aayega
LETTER_PREFIX = "LOR-"                 # letter code = LOR- + certificate code
HR_SIG = "signatures/hr.png"           # poori company ka ek hi signature
SIG_READ_LIMIT = 700_000

pub = Blueprint("certs_public", __name__)               # public: no login, outside /portal


# ------------------------------------------------------------------ helpers
def new_code():
    group = lambda: "".join(secrets.choice(ALPHABET) for _ in range(4))  # noqa: E731
    return f"SEPT-{group()}-{group()}"


def _uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def _nice(d):
    d = date.fromisoformat(str(d)[:10])
    return f"{d.day} {d:%B %Y}"


def duration_text(row):
    if not (row.get("starts_on") and row.get("ends_on")):
        return ""
    return f"{_nice(row['starts_on'])} \u2013 {_nice(row['ends_on'])}"


def _sig(path):
    if not path:
        return None
    try:
        return supa.download(path, SIG_READ_LIMIT)
    except supa.SupabaseError:
        return None


def build_pdf(row):
    right = _sig(HR_SIG)
    data = {"name": row["full_name"], "domain": row["domain_name"], "duration": duration_text(row),
            "left_title": "",
            "right_title": SIGNER_TITLE,
            "code": row["code"], "verify_url": url_for("certs_public.verify", code=row["code"], _external=True)}
    return certrender.render_pdf(os.path.join(current_app.root_path, "static", "assets", "certificate-template.png"),
                                 certrender.load_layout(), data, right_sig=right)

def build_letter_pdf(row):
    code = LETTER_PREFIX + row["code"]
    data = {"name": row["full_name"], "domain": row["domain_name"],
            "start": _nice(row["starts_on"]) if row.get("starts_on") else "",
            "end": _nice(row["ends_on"]) if row.get("ends_on") else "",
            "date": _nice(row["letter_date"]), "title": SIGNER_TITLE, "code": code,
            "verify_url": url_for("certs_public.verify", code=code, _external=True)}
    return certrender.render_letter(os.path.join(current_app.root_path, "static", "assets", "recommendation-template.png"),
                                    data, sig=_sig(HR_SIG))

# ------------------------------------------------------------------ signature (one for the whole company)
@bp.route("/account/signature", methods=["GET", "POST"])
@super_required
def signature():
    if request.method == "POST":
        if request.form.get("action") == "remove":
            supa.remove_files([HR_SIG])
            flash("Signature removed. Certificates cannot be issued until a new one is uploaded.", "warn")
            return redirect(url_for("lms.signature"))
        upload = request.files.get("signature")
        if not upload or not upload.filename:
            flash("Choose a signature image first.", "error")
        else:
            try:
                png = certrender.prepare_signature(upload.read(600_001))
            except ValueError as err:
                flash(str(err), "error")
            else:
                supa.upload(HR_SIG, png, "image/png")
                flash("Signature saved. It now appears on every certificate.", "success")
        return redirect(url_for("lms.signature"))
    return render_template("lms/admin/signature.html", has_sig=bool(_sig(HR_SIG)), signer_title=SIGNER_TITLE)


@bp.route("/account/signature.png")
@super_required
def signature_image():
    data = _sig(HR_SIG)
    if not data:
        abort(404)
    return send_file(io.BytesIO(data), mimetype="image/png", max_age=0)


@bp.route("/admin/certificates")
@admin_required
def admin_certs():
    user = current_user()
    domains = _domains_for(user)
    domain_id = scope_domain(request.args) or (domains[0]["id"] if domains else None)
    interns, certs, has_sig = [], [], False
    if domain_id:
        interns, certs, has_sig = supa.parallel(
            lambda: interns_in(domain_id, "id,full_name,email,is_active", order="full_name.asc", active_only=True),
            lambda: supa.select("certificates", filters={"domain_id": domain_id}, order="issued_at.desc"),
            lambda: bool(_sig(HR_SIG)))
    return render_template("lms/admin/certificates.html", domains=domains, domain_id=domain_id, interns=interns,
                           certs=certs, issued={c["user_id"]: c for c in certs}, duration_text=duration_text,
                           has_sig=has_sig, signer_title=SIGNER_TITLE)


@bp.route("/admin/certificates/issue", methods=["POST"])
@admin_required
def admin_cert_issue():
    domain_id = _uuid(request.form.get("domain_id"))
    back = redirect(url_for("lms.admin_certs", domain=domain_id or ""))
    if not domain_id:
        abort(404)
    require_domain(domain_id)
    domain = supa.one("domains", id=domain_id)
    if not domain:
        abort(404)
    try:
        starts, ends = date.fromisoformat(request.form.get("starts_on", "")), date.fromisoformat(request.form.get("ends_on", ""))
    except ValueError:
        flash("Enter both internship dates.", "error")
        return back
    if ends < starts:
        flash("The end date cannot be before the start date.", "error")
        return back
    if not _sig(HR_SIG):
        flash("The HR signature has not been uploaded yet. Ask the super admin to add it first.", "error")
        return back
    wanted = {i for i in (_uuid(v) for v in request.form.getlist("intern_ids")) if i}
    have = {c["user_id"] for c in supa.select("certificates", filters={"domain_id": domain_id}, columns="user_id")}
    interns = [i for i in interns_in(domain_id, "id,full_name", active_only=True) if i["id"] in wanted and i["id"] not in have]
    made = 0
    for intern in interns:
        for _ in range(5):                                          # new code if one ever collides
            try:
                supa.insert("certificates", {
                    "code": new_code(), "user_id": intern["id"], "domain_id": domain_id,
                    "full_name": intern["full_name"], "domain_name": domain["name"],
                    "signer_title": SIGNER_TITLE, "signer_sig": HR_SIG, "starts_on": starts.isoformat(), "ends_on": ends.isoformat()})
                made += 1
                break
            except supa.SupabaseError:
                continue
    flash(f"{made} certificate(s) issued." if made else "Nothing to issue (already issued, or none selected).", "success" if made else "warn")
    return back


@bp.route("/admin/certificates/<code>/revoke", methods=["POST"])
@admin_required
def admin_cert_revoke(code):
    row = supa.one("certificates", code=code.upper())
    if not row:
        abort(404)
    require_domain(row["domain_id"])
    supa.update("certificates", {"revoked": not row["revoked"]}, filters={"id": row["id"]})
    flash("Certificate restored." if row["revoked"] else "Certificate revoked.", "success")
    return redirect(url_for("lms.admin_certs", domain=row["domain_id"]))

@bp.route("/admin/certificates/<code>/delete", methods=["POST"])
@admin_required
def admin_cert_delete(code):
    row = supa.one("certificates", code=code.upper())
    if not row:
        abort(404)
    require_domain(row["domain_id"])
    if not row["revoked"]:
        flash("Revoke the certificate first, then you can delete it.", "error")
    else:
        supa.delete("certificates", filters={"id": row["id"]})
        flash("Certificate deleted. You can issue a fresh one for this intern.", "success")
    return redirect(url_for("lms.admin_certs", domain=row["domain_id"]))

@bp.route("/admin/certificates/<code>/letter-date", methods=["POST"])
@admin_required
def admin_letter_date(code):
    row = supa.one("certificates", code=code.upper())
    if not row:
        abort(404)
    require_domain(row["domain_id"])
    raw = request.form.get("letter_date", "").strip()
    try:
        value = date.fromisoformat(raw).isoformat() if raw else None
    except ValueError:
        flash("Enter a valid letter date.", "error")
        return redirect(url_for("lms.admin_certs", domain=row["domain_id"]))
    supa.update("certificates", {"letter_date": value}, filters={"id": row["id"]})
    flash("Recommendation letter date saved." if value else "Recommendation letter removed.", "success")
    return redirect(url_for("lms.admin_certs", domain=row["domain_id"]))

@bp.route("/admin/certificates/letters", methods=["POST"])
@admin_required
def admin_letters_bulk():
    domain_id = _uuid(request.form.get("domain_id"))
    if not domain_id:
        abort(404)
    require_domain(domain_id)
    back = redirect(url_for("lms.admin_certs", domain=domain_id))
    try:
        when = date.fromisoformat(request.form.get("letter_date", "")).isoformat()
    except ValueError:
        flash("Choose the letter date.", "error")
        return back
    wanted = set(request.form.getlist("codes"))
    rows = [r for r in supa.select("certificates", filters={"domain_id": domain_id})
            if r["code"] in wanted and not r["revoked"]]
    for r in rows:
        supa.update("certificates", {"letter_date": when}, filters={"id": r["id"]})
    flash(f"{len(rows)} recommendation letter(s) assigned." if rows else "Select at least one intern.",
          "success" if rows else "warn")
    return back

# ------------------------------------------------------------------ intern + admin: list and download
@bp.route("/certificates")
@login_required
def my_certificates():
    rows = supa.select("certificates", filters={"user_id": current_user()["id"], "revoked": False}, order="issued_at.desc")
    return render_template("lms/intern/certificates.html", certs=rows, duration_text=duration_text)


@bp.route("/certificates/<code>/download")
@login_required
def cert_download(code):
    row, user = supa.one("certificates", code=code.upper()), current_user()
    if not row or row["revoked"]:
        abort(404)
    if user["role"] == "intern" and row["user_id"] != user["id"]:
        abort(404)
    if user["role"] == "admin":
        ids = admin_domain_ids(user)
        if ids is not None and row["domain_id"] not in ids:
            abort(404)
    return send_file(io.BytesIO(build_pdf(row)), mimetype="application/pdf", as_attachment=False, download_name=f"Certificate-{row['code']}.pdf")

@bp.route("/certificates/<code>/letter")
@login_required
def letter_download(code):
    row, user = supa.one("certificates", code=code.upper()), current_user()
    if not row or row["revoked"] or not row.get("letter_date"):
        abort(404)
    if user["role"] == "intern" and row["user_id"] != user["id"]:
        abort(404)
    if user["role"] == "admin":
        ids = admin_domain_ids(user)
        if ids is not None and row["domain_id"] not in ids:
            abort(404)
    return send_file(io.BytesIO(build_letter_pdf(row)), mimetype="application/pdf", as_attachment=False,
                     download_name=f"Recommendation-Letter-{row['code']}.pdf")

# ------------------------------------------------------------------ public verification
@pub.route("/verify", methods=["GET", "POST"])
def verify_form():
    if request.method == "POST":
        code = "".join(ch for ch in request.form.get("code", "").upper() if ch.isalnum() or ch == "-")[:32]
        return redirect(url_for("certs_public.verify", code=code or "-"))
    return render_template("verify.html", row=None, code=None, duration="")


@pub.route("/verify/<code>")
def verify(code):
    code = code.strip().upper()[:32]
    is_letter = code.startswith(LETTER_PREFIX)
    row = supa.one("certificates", code=code[len(LETTER_PREFIX):] if is_letter else code)
    if is_letter and row and not row.get("letter_date"):
        row = None                                   # letter was never issued
    resp = current_app.make_response(render_template(
        "verify.html", row=row, code=code, is_letter=is_letter,
        duration=duration_text(row) if row else "",
        letter_date=_nice(row["letter_date"]) if row and row.get("letter_date") else ""))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Cache-Control"] = "no-store"
    return resp