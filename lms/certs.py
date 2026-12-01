"""Certificates: issue (admin), download (intern/admin), signatures, public verification page."""
import io
import os
import secrets
import uuid
from datetime import date

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for

from . import bp, certrender, supa
from .admin_routes import _domains_for, interns_in, require_domain, scope_domain
from .auth import admin_domain_ids, admin_required, current_user, login_required

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"            # no 0/O/1/I, so codes are easy to read out
CEO_NAME = os.environ.get("CERT_CEO_NAME", "Anas Waqas")  # left signatory (fixed)
CEO_TITLE = os.environ.get("CERT_CEO_TITLE", "CEO & Co-founder")
SIGNER_TITLE = os.environ.get("CERT_SIGNER_TITLE", "Co-founder")   # right signatory designation
CEO_SIG = "signatures/ceo.png"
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
    left, right = supa.parallel(lambda: _sig(CEO_SIG), lambda: _sig(row.get("signer_sig")))
    data = {"name": row["full_name"], "domain": row["domain_name"], "duration": duration_text(row),
            "left_name": CEO_NAME, "left_title": CEO_TITLE,
            "right_name": row.get("signer_name") or "", "right_title": row.get("signer_title") or SIGNER_TITLE,
            "code": row["code"], "verify_url": url_for("certs_public.verify", code=row["code"], _external=True)}
    return certrender.render_pdf(os.path.join(current_app.root_path, "static", "assets", "certificate-template.png"),
                                 certrender.load_layout(), data, left_sig=left, right_sig=right)


# ------------------------------------------------------------------ signatures
@bp.route("/account/signature", methods=["GET", "POST"])
@admin_required
def signature():
    user = current_user()
    if request.method == "POST":
        who = request.form.get("who", "me")
        if who not in ("me", "ceo") or (who == "ceo" and user["role"] != "super_admin"):
            abort(403)
        upload = request.files.get("signature")
        if not upload or not upload.filename:
            flash("Choose a signature image first.", "error")
        else:
            try:
                png = certrender.prepare_signature(upload.read(600_001))
            except ValueError as err:
                flash(str(err), "error")
            else:
                path = CEO_SIG if who == "ceo" else f"signatures/{user['id']}.png"
                supa.upload(path, png, "image/png")
                if who == "me":
                    supa.update("users", {"signature_path": path}, filters={"id": user["id"]})
                flash("Signature saved.", "success")
        return redirect(url_for("lms.signature"))
    has_ceo = bool(_sig(CEO_SIG)) if user["role"] == "super_admin" else False
    return render_template("lms/admin/signature.html", has_mine=bool(user.get("signature_path")), has_ceo=has_ceo,
                           ceo_name=CEO_NAME)


@bp.route("/account/signature/<who>.png")
@admin_required
def signature_image(who):
    user = current_user()
    if who == "ceo" and user["role"] == "super_admin":
        path = CEO_SIG
    elif who == "me":
        path = user.get("signature_path")
    else:
        abort(404)
    data = _sig(path)
    if not data:
        abort(404)
    return send_file(io.BytesIO(data), mimetype="image/png")


# ------------------------------------------------------------------ admin: issue / revoke
def _signers(domain_id):
    ids = [r["user_id"] for r in supa.select("domain_admins", filters={"domain_id": domain_id}, columns="user_id")]
    if not ids:
        return []
    return supa.select("users", filters=[("id", "in", ids)], columns="id,full_name,signature_path,is_active", order="full_name.asc")


@bp.route("/admin/certificates")
@admin_required
def admin_certs():
    user = current_user()
    domains = _domains_for(user)
    domain_id = scope_domain(request.args) or (domains[0]["id"] if domains else None)
    interns, signers, certs = [], [], []
    if domain_id:
        interns, signers, certs = supa.parallel(
            lambda: interns_in(domain_id, "id,full_name,email,is_active", order="full_name.asc", active_only=True),
            lambda: _signers(domain_id),
            lambda: supa.select("certificates", filters={"domain_id": domain_id}, order="issued_at.desc"))
    return render_template("lms/admin/certificates.html", domains=domains, domain_id=domain_id, interns=interns,
                           signers=[s for s in signers if s["is_active"]], certs=certs,
                           issued={c["user_id"]: c for c in certs}, duration_text=duration_text, ceo_name=CEO_NAME)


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
    signer_id = _uuid(request.form.get("signer_id"))
    signer = supa.one("users", id=signer_id) if signer_id else None
    if (not signer or not signer["is_active"] or not signer.get("signature_path") or not supa.select(
            "domain_admins", filters={"domain_id": domain_id, "user_id": signer["id"]}, columns="user_id", limit=1)):
        flash("Pick a signer of this domain who has uploaded a signature.", "error")
        return back
    if not _sig(CEO_SIG):
        flash(f"Upload {CEO_NAME}'s signature first (Signature page, super admin).", "error")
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
                    "signer_id": signer["id"], "signer_name": signer["full_name"], "signer_title": SIGNER_TITLE,
                    "signer_sig": signer["signature_path"], "starts_on": starts.isoformat(), "ends_on": ends.isoformat()})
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
    return send_file(io.BytesIO(build_pdf(row)), mimetype="application/pdf", download_name=f"Certificate-{row['code']}.pdf")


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
    row = supa.one("certificates", code=code)
    resp = current_app.make_response(render_template("verify.html", row=row, code=code, duration=duration_text(row) if row else ""))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Cache-Control"] = "no-store"
    return resp
