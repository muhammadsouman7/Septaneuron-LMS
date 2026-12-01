"""Certificate flow tests (no network): fake Supabase, real PDF rendering, QR decoded back from the PDF."""
import io
import os
import re
import shutil
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("FLASK_SECRET_KEY", "test-secret")

import pytest  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

import lms.supa as supa  # noqa: E402


class DB:
    def __init__(self):
        self.t = {k: [] for k in ("domains", "users", "domain_admins", "intern_domains", "certificates")}
        self.files = {}

    @staticmethod
    def _match(row, filters):
        for col, op, val in supa._norm(filters):
            v = row.get(col)
            if (op == "eq" and v != val) or (op == "in" and v not in val):
                return False
        return True

    def select(self, table, *, filters=None, columns="*", order=None, limit=None):
        rows = [dict(r) for r in self.t[table] if self._match(r, filters)]
        if order:
            col, direction = order.split(".")[:2]
            rows.sort(key=lambda r: str(r.get(col) or ""), reverse=direction == "desc")
        return rows[:limit] if limit else rows

    def one(self, table, **eq):
        rows = self.select(table, filters=eq, limit=1)
        return rows[0] if rows else None

    def insert(self, table, row):
        row = dict(row)
        row.setdefault("id", str(uuid.uuid4()))
        row.setdefault("revoked", False)
        row.setdefault("issued_at", "2026-12-01T00:00:00+00:00")
        if table == "certificates" and any(r["code"] == row["code"] or (r["user_id"], r["domain_id"]) == (row["user_id"], row["domain_id"]) for r in self.t[table]):
            raise supa.SupabaseError("Supabase 409: 23505 duplicate")
        self.t[table].append(row)
        return dict(row)

    def update(self, table, values, *, filters):
        out = []
        for r in self.t[table]:
            if self._match(r, filters):
                r.update(values)
                out.append(dict(r))
        return out


def sig_jpg():
    im = Image.new("RGB", (400, 140), "white")
    ImageDraw.Draw(im).line([(10, 100), (80, 30), (150, 110), (230, 40), (380, 90)], fill=(10, 10, 80), width=6)
    b = io.BytesIO()
    im.save(b, "JPEG")
    return b.getvalue()


@pytest.fixture()
def env(monkeypatch):
    db = DB()
    for n in ("select", "one", "insert", "update"):
        monkeypatch.setattr(supa, n, getattr(db, n))
    monkeypatch.setattr(supa, "upload", lambda path, data, ctype="": db.files.__setitem__(path, data))

    def download(path, limit):
        if path not in db.files:
            raise supa.SupabaseError("Supabase 404")
        return db.files[path]
    monkeypatch.setattr(supa, "download", download)
    from app import app
    import lms.certs as certs
    app.config.update(TESTING=True)
    web = db.insert("domains", {"name": "Web Development", "slug": "web"})
    other = db.insert("domains", {"name": "Python Programming", "slug": "py"})
    base = {"password_hash": "x", "must_change_password": False, "is_active": True, "domain_id": None}
    root = db.insert("users", {**base, "email": "root@x.com", "full_name": "Root", "role": "super_admin"})
    adm = db.insert("users", {**base, "email": "adm@x.com", "full_name": "Muhammad Ahmed Raza", "role": "admin"})
    adm2 = db.insert("users", {**base, "email": "adm2@x.com", "full_name": "Other Admin", "role": "admin"})
    ali = db.insert("users", {**base, "email": "ali@x.com", "full_name": "Ali Khan", "role": "intern", "domain_id": web["id"]})
    sara = db.insert("users", {**base, "email": "sara@x.com", "full_name": "Sara Noor", "role": "intern", "domain_id": web["id"]})
    for u in (adm,):
        db.insert("domain_admins", {"domain_id": web["id"], "user_id": u["id"]})
    db.insert("domain_admins", {"domain_id": other["id"], "user_id": adm2["id"]})
    for u in (ali, sara):
        db.insert("intern_domains", {"user_id": u["id"], "domain_id": web["id"]})
    monkeypatch.setattr(certs, "interns_in", lambda d, cols="*", order=None, active_only=False: [
        dict(u) for u in db.t["users"] if u["role"] == "intern" and u["domain_id"] == d])
    monkeypatch.setattr(certs, "_domains_for", lambda user: db.t["domains"])
    return dict(db=db, app=app, web=web, other=other, root=root, adm=adm, adm2=adm2, ali=ali, sara=sara)


def client(env, user):
    c = env["app"].test_client()
    with c.session_transaction() as s:
        s["uid"] = user["id"]
        s["csrf"] = "tok"
    return c


def post(c, path, data=None, **kw):
    return c.post(path, data={**(data or {}), "_csrf": "tok"}, **kw)


def upload_sig(c, who, data=None, name="sig.jpg"):
    return post(c, "/portal/account/signature", {"who": who, "signature": (io.BytesIO(data or sig_jpg()), name)}, content_type="multipart/form-data")


def test_full_certificate_flow(env):
    db = env["db"]
    root, adm = client(env, env["root"]), client(env, env["adm"])
    form = {"domain_id": env["web"]["id"], "signer_id": env["adm"]["id"], "starts_on": "2026-12-14", "ends_on": "2027-02-13",
            "intern_ids": [env["ali"]["id"], env["sara"]["id"]]}

    # signatures are required before issuing
    assert upload_sig(adm, "me").status_code == 302 and db.one("users", id=env["adm"]["id"])["signature_path"]
    post(adm, "/portal/admin/certificates/issue", form)
    assert not db.t["certificates"]                                   # CEO signature missing
    assert upload_sig(adm, "ceo").status_code == 403                  # only super admin can upload the CEO's
    assert upload_sig(root, "ceo").status_code == 302 and "signatures/ceo.png" in db.files
    assert Image.open(io.BytesIO(db.files["signatures/ceo.png"])).mode == "RGBA"   # white ink, transparent

    # bad signature files rejected
    n = len(db.files)
    upload_sig(adm, "me", b"not an image", "x.png")
    assert len(db.files) == n

    # issue: validation + success
    post(adm, "/portal/admin/certificates/issue", {**form, "ends_on": "2026-01-01"})
    assert not db.t["certificates"]
    post(adm, "/portal/admin/certificates/issue", {**form, "signer_id": env["adm2"]["id"]})   # signer not in this domain
    assert not db.t["certificates"]
    assert post(adm, "/portal/admin/certificates/issue", form).status_code == 302
    certs = db.t["certificates"]
    assert len(certs) == 2 and len({c["code"] for c in certs}) == 2
    assert all(re.fullmatch(r"SEPT-[A-Z2-9]{4}-[A-Z2-9]{4}", c["code"]) for c in certs)
    post(adm, "/portal/admin/certificates/issue", form)               # no duplicates
    assert len(db.t["certificates"]) == 2
    # another domain's admin cannot issue for this domain
    assert post(client(env, env["adm2"]), "/portal/admin/certificates/issue", form).status_code == 404
    assert "Ali Khan" in adm.get("/portal/admin/certificates?domain=" + env["web"]["id"]).get_data(as_text=True)

    # intern downloads own PDF; text + QR are right
    ali_cert = next(c for c in certs if c["user_id"] == env["ali"]["id"])
    ali = client(env, env["ali"])
    r = ali.get(f"/portal/certificates/{ali_cert['code']}/download")
    assert r.status_code == 200 and r.data[:4] == b"%PDF"
    if shutil.which("pdftotext"):
        open("/tmp/c.pdf", "wb").write(r.data)
        txt = subprocess.run(["pdftotext", "/tmp/c.pdf", "-"], capture_output=True, text=True).stdout
        for needle in ("Ali Khan", "Web Development", "14 December 2026", "13 February 2027", "Anas Waqas", "CEO & Co-founder",
                       "Muhammad Ahmed Raza", "Co-founder", ali_cert["code"]):
            assert needle in txt, needle
    if shutil.which("pdftoppm"):
        import cv2
        subprocess.run(["pdftoppm", "-r", "300", "-png", "-singlefile", "/tmp/c.pdf", "/tmp/c"], check=True)
        decoded = cv2.QRCodeDetector().detectAndDecode(cv2.imread("/tmp/c.png"))[0]
        assert decoded.endswith("/verify/" + ali_cert["code"]), decoded
    assert ali.get("/portal/certificates").status_code == 200
    sara_cert = next(c for c in certs if c["user_id"] == env["sara"]["id"])
    assert ali.get(f"/portal/certificates/{sara_cert['code']}/download").status_code == 404   # not theirs

    # public verification
    pub = env["app"].test_client()
    html = pub.get(f"/verify/{ali_cert['code']}").get_data(as_text=True)
    assert "Valid certificate" in html and "Ali Khan" in html and "14 December 2026" in html
    assert "Not found" in pub.get("/verify/SEPT-AAAA-BBBB").get_data(as_text=True)
    assert pub.get(f"/verify/{ali_cert['code']}").headers["X-Robots-Tag"].startswith("noindex")

    # revoke
    assert post(adm, f"/portal/admin/certificates/{ali_cert['code']}/revoke").status_code == 302
    assert "revoked" in pub.get(f"/verify/{ali_cert['code']}").get_data(as_text=True).lower()
    assert ali.get(f"/portal/certificates/{ali_cert['code']}/download").status_code == 404
