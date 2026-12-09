import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from flask import Flask, abort, redirect, render_template, request, send_from_directory, session
from PIL import Image, UnidentifiedImageError

app = Flask(__name__, static_folder="public", static_url_path="")
password = os.environ["HL_ADMIN_PASSWORD"]
if len(password) < 16:
    raise RuntimeError("Se requiere una clave de administración fuerte.")
app.config.update(SECRET_KEY=hashlib.sha256(("sesion-hl:" + password).encode()).digest(),
                  SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=timedelta(hours=4),
                  MAX_CONTENT_LENGTH=128 * 1024 * 1024)
data = Path(os.environ.get("HL_DATA_DIR", "/data"))
if os.getenv("RAILWAY_ENVIRONMENT_ID") and not os.path.ismount(data):
    raise RuntimeError("El volumen de contenido debe estar montado.")
files = data / "archivos"
files.mkdir(parents=True, exist_ok=True)
schema = json.loads(Path("fields.json").read_text())
defaults = {key: field["default"] for key, field in schema.items()}

media_formats = {"f2": "f4", "f19": "f21", "f24": "f26", "f27": "f29"}

def database():
    return sqlite3.connect(data / "contenido.sqlite", timeout=15)

with closing(database()) as conn, conn:
    conn.execute("CREATE TABLE IF NOT EXISTS page (id INTEGER PRIMARY KEY, revision INTEGER, content TEXT)")
    conn.execute("INSERT OR IGNORE INTO page VALUES (1, 0, '{}')")

def current():
    with closing(database()) as conn:
        revision, raw = conn.execute("SELECT revision,content FROM page WHERE id=1").fetchone()
    return revision, defaults | json.loads(raw)

@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    if request.path.startswith("/admin") or request.path == "/":
        response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/")
def home():
    return render_template("home.html", values=current()[1])

@app.get("/archivos/<name>")
def uploaded(name):
    response = send_from_directory(files, name, conditional=True)
    response.headers["Content-Security-Policy"] = "sandbox"
    return response

def csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]

def verify_csrf():
    if not session.get("csrf") or not secrets.compare_digest(session["csrf"], request.form.get("csrf", "")):
        abort(403)

@app.get("/admin/acceso")
def old_login():
    return redirect("/admin", code=302)

def login():
    error = None
    if request.method == "POST":
        verify_csrf()
        if hmac.compare_digest(request.form.get("clave", "").encode(), password.encode()):
            session.clear()
            session.permanent = True
            session["admin"] = True
            return redirect("/admin", code=303)
        error = "Clave incorrecta."
    return render_template("login.html", csrf=csrf(), error=error), 401 if error else 200

def validate_url(value, kind):
    parsed = urlsplit(value)
    if not value or any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
        raise ValueError("Usa una dirección válida.")
    if value.startswith("/") and not value.startswith("//"):
        return
    if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
        return
    if kind == "link" and (value.startswith("#") or parsed.scheme in ("mailto", "tel")):
        return
    raise ValueError("Usa HTTPS, una ruta del sitio o un enlace de contacto.")

def store_file(upload, kind):
    prefix = upload.stream.read(32)
    upload.stream.seek(0)
    if prefix.startswith(b"%PDF-") and kind == "link":
        ext = "pdf"
    elif prefix[4:8] == b"ftyp" and prefix[8:12] in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V "):
        ext = "mp4"
    elif prefix.startswith(bytes.fromhex("1a45dfa3")):
        ext = "webm"
    else:
        try:
            with Image.open(upload.stream) as picture:
                ext = {"JPEG":"jpg", "PNG":"png", "WEBP":"webp", "GIF":"gif"}.get(picture.format)
                picture.verify()
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as err:
            raise ValueError("El archivo no es un formato admitido.") from err
        if not ext:
            raise ValueError("Formato de imagen no admitido.")
    upload.stream.seek(0)
    filename = uuid4().hex + "." + ext
    return filename

@app.route("/admin", methods=["GET", "POST"])
def editor():
    if not session.get("admin"):
        return login()
    if request.method == "POST" and request.form.get("accion") == "salir":
        verify_csrf()
        session.clear()
        return redirect("/admin", code=303)
    revision, values = current()
    def form(error=None, status=200):
        return render_template("editor.html", schema=schema, values=values, revision=revision,
                               csrf=csrf(), error=error, published=session.pop("publicado", False)), status
    if request.method == "GET":
        return form()
    verify_csrf()
    previous = request.form.get("revision", type=int)
    if revision != previous:
        return form("Otra sesión publicó cambios. Revisa la versión actual antes de editar.", 409)
    values.update({key: request.form.get(key, values[key]).strip() for key in schema})
    candidate = values.copy()
    pending = []
    saved = []
    try:
        for key, field in schema.items():
            kind = field["kind"]
            value = values[key]
            upload = request.files.get(key + "_file")
            if upload and upload.filename and kind in ("media", "link"):
                filename = store_file(upload, kind)
                pending.append((upload, files / filename))
                value = "/archivos/" + filename
                if kind == "media":
                    candidate[media_formats[key]] = (
                        "video" if filename.endswith((".mp4", ".webm")) else "imagen"
                    )
            if len(value) > 4000:
                raise ValueError("El campo supera los 4000 caracteres.")
            if kind in ("link", "media"):
                validate_url(value, kind)
            if kind == "type" and value not in ("imagen", "video"):
                raise ValueError("Selecciona imagen o video.")
            if kind != "type":
                candidate[key] = value
        for upload, target in pending:
            saved.append(target)
            upload.save(target)
        with closing(database()) as conn, conn:
            result = conn.execute("UPDATE page SET revision=revision+1,content=? WHERE id=1 AND revision=?",
                                  (json.dumps(candidate, ensure_ascii=False), previous))
            if result.rowcount != 1:
                for target in saved:
                    target.unlink(missing_ok=True)
                revision, values = current()
                return form("Otra sesión publicó cambios. Revisa la versión actual antes de editar.", 409)
    except Exception as err:
        for target in saved:
            target.unlink(missing_ok=True)
        if isinstance(err, ValueError):
            return form(f"{field['group']} · {field['label']}. {err} Si elegiste archivos, vuelve a seleccionarlos.", 400)
        raise
    session["publicado"] = True
    return redirect("/admin", code=303)

@app.errorhandler(413)
def too_large(error):
    return "Los archivos de una publicación deben sumar menos de 128 MB. Vuelve al panel y utiliza un archivo más pequeño o una URL HTTPS.", 413
