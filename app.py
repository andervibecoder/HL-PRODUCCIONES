import errno
import fcntl
import re
import time
import hashlib
import hmac
import json
import tempfile
import zipfile
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree.ElementTree import Element, SubElement, tostring

from flask import Flask, Response, abort, redirect, render_template, request, send_file, send_from_directory, session, url_for
from PIL import Image, UnidentifiedImageError

from lead_mail import mail_config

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
public_origin = os.getenv("HL_PUBLIC_URL", "https://hl-producciones-production.up.railway.app").rstrip("/")
schema = json.loads(Path("fields.json").read_text())
defaults = {key: field["default"] for key, field in schema.items()}

legacy_links = {"f5":"#inicio","f7":"#inicio","f9":"#conceptos","f11":"#experiencias","f13":"#contacto","f22":"/media/portafolio.pdf","f30":"https://wa.me/573024646764?text=Quiero%20consultar%20por%20Golden%20Luxe","f32":"https://wa.me/573024646764?text=Quiero%20consultar%20por%20White%20Sensation","f34":"/media/conceptos.pdf"}

media_formats = {"f2": "f4", "f19": "f21", "f24": "f26", "f27": "f29"}

def database():
    return sqlite3.connect(data / "contenido.sqlite", timeout=15)

with closing(database()) as conn, conn:
    conn.execute("CREATE TABLE IF NOT EXISTS page (id INTEGER PRIMARY KEY, revision INTEGER, content TEXT)")
    conn.execute("INSERT OR IGNORE INTO page VALUES (1, 0, '{}')")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS request_limits (
            action TEXT NOT NULL, visitor TEXT NOT NULL, attempts INTEGER NOT NULL,
            expires INTEGER NOT NULL, PRIMARY KEY (action, visitor)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS request_limits_expires ON request_limits(expires)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lead_followup (
            lead_id INTEGER PRIMARY KEY, status TEXT NOT NULL
                CHECK (status IN ('nueva', 'contactada', 'cerrada'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lead_mail (
            submission TEXT PRIMARY KEY, queued INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY,
            submission TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT NOT NULL,
            city TEXT NOT NULL,
            event_date TEXT NOT NULL,
            message TEXT NOT NULL
        )
    """)

def current():
    with closing(database()) as conn:
        revision, raw = conn.execute("SELECT revision,content FROM page WHERE id=1").fetchone()
    content = json.loads(raw)
    if content.get("f2") == "/media/marca.webp":
        content.pop("f2")
    previous_defaults = {"f18":"Performance, vestuario y producción\npara eventos memorables.","f15":"https://wa.me/573024646764?text=Hola%2C%20quiero%20cotizar%20un%20evento.","f53":"High Level Producciones. Performance, vestuario y producción escénica para eventos. Explora nuestros conceptos y cotiza tu evento."}
    for key, old in previous_defaults.items():
        if content.get(key) == old:
            content.pop(key)
    for key, old in legacy_links.items():
        if content.get(key) == old:
            content.pop(key)
    return revision, defaults | content

app.jinja_env.globals["site_values"] = lambda: current()[1]

# Variant names are generated from the bundled images during the build.
variant_sources = {}
for variant in Path("public/media").glob("*/*.variant-*.webp"):
    original, width = variant.stem.rsplit(".variant-", 1)
    source = "/" + str((variant.parent / (original + ".webp")).relative_to("public"))
    variant_sources.setdefault(source, []).append(f"/{variant.relative_to('public')} {width}w")

app.jinja_env.globals["photo_srcset"] = lambda url: ", ".join(variant_sources.get(url, ()))

@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    embedded = request.path == "/admin" and request.args.get("en_pagina") == "1"
    response.headers["X-Frame-Options"] = "SAMEORIGIN" if embedded else "DENY"
    if embedded:
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    if request.path.startswith("/admin") or request.endpoint in ("home", "module_page", "submit_lead"):
        response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/")
def home():
    return render_template("home.html", values=current()[1], canonical=public_origin + url_for("home"))

@app.get("/archivos/<name>")
def uploaded(name):
    response = send_from_directory(files, name, conditional=True)
    response.headers["Content-Security-Policy"] = "sandbox"
    return response

def csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]

app.jinja_env.globals["csrf_token"] = csrf

def verify_csrf():
    if not session.get("csrf") or not secrets.compare_digest(session["csrf"], request.form.get("csrf", "")):
        abort(403)

def reserve_request(action, maximum, seconds):
    address = request.remote_addr or "desconocida"
    if os.getenv("RAILWAY_ENVIRONMENT_ID"):
        address = request.headers.get("X-Real-IP") or address
    visitor = hmac.digest(app.secret_key, address.encode(), "sha256").hex()
    now = int(time.time())
    with closing(database()) as conn, conn:
        conn.execute("DELETE FROM request_limits WHERE expires <= ?", (now,))
        result = conn.execute("""
            INSERT INTO request_limits (action, visitor, attempts, expires)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(action, visitor) DO UPDATE SET attempts = attempts + 1
            WHERE attempts < ?
        """, (action, visitor, now + seconds, maximum))
        if result.rowcount == 1:
            return 0
        expires, = conn.execute(
            "SELECT expires FROM request_limits WHERE action = ? AND visitor = ?",
            (action, visitor),
        ).fetchone()
        return expires - now


@app.get("/admin/acceso")
def old_login():
    return redirect("/admin", code=302)

def login():
    error = None
    if request.method == "POST":
        verify_csrf()
        wait = reserve_request("login", 5, 15 * 60)
        if wait:
            return render_template("login.html", csrf=csrf(),
                                   error="Demasiados intentos. Intenta de nuevo en unos minutos."), 429, {"Retry-After": str(wait)}
        if hmac.compare_digest(request.form.get("clave", "").encode(), password.encode()):
            session.clear()
            session.permanent = True
            session["admin"] = True
            destination = request.full_path if request.args.get("en_pagina") == "1" else url_for("home")
            return redirect(destination, code=303)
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
    if request.args.get("accion") == "subir-video":
        if not session.get("admin"):
            abort(401)
        return receive_video_chunk()
    if not session.get("admin"):
        return login()
    if request.method == "POST" and request.form.get("accion") == "salir":
        verify_csrf()
        session.clear()
        return redirect("/admin", code=303)
    embedded = request.args.get("en_pagina") == "1"
    if request.method == "GET" and embedded and request.args.get("guardado") == "1":
        return render_template("edit-saved.html")
    if request.args.get("modulo"):
        return catalog_editor(request.args["modulo"])
    revision, values = current()
    group = request.args.get("grupo")
    field = request.args.get("campo")
    selected = {
        key: spec for key, spec in schema.items()
        if (not group or spec["group"] == group) and (not field or key == field)
    }
    if not selected:
        abort(404)
    def form(error=None, status=200):
        return render_template("editor.html", schema=selected, values=values, revision=revision,
                               csrf=csrf(), error=error, published=session.pop("publicado", False)), status
    if request.method == "GET":
        return form()
    verify_csrf()
    previous = request.form.get("revision", type=int)
    if revision != previous:
        return form("Otra sesión publicó cambios. Revisa la versión actual antes de editar.", 409)
    values.update({key: request.form.get(key, values[key]).strip() for key in selected})
    candidate = values.copy()
    pending = []
    saved = []
    try:
        for key, field in selected.items():
            kind = field["kind"]
            value = values[key]
            upload = request.files.get(key + "_file")
            if upload and upload.filename and kind in ("media", "link"):
                filename = store_file(upload, kind)
                pending.append((upload, files / filename))
                value = "/archivos/" + filename

            if len(value) > 4000:
                raise ValueError("El campo supera los 4000 caracteres.")
            if kind in ("link", "media"):
                validate_url(value, kind)
            if kind == "type" and value not in ("imagen", "video"):
                raise ValueError("Selecciona imagen o video.")
            candidate[key] = value
        for key, format_key in media_formats.items():
            if key in selected and request.files.get(key + "_file"):
                candidate[format_key] = "video" if candidate[key].endswith((".mp4", ".webm")) else "imagen"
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
    if embedded:
        return redirect(url_for("editor", en_pagina=1, guardado=1), code=303)
    session["publicado"] = True
    return redirect("/admin", code=303)

@app.errorhandler(413)
def too_large(error):
    return "Los archivos de una publicación deben sumar menos de 128 MB. Vuelve al panel y utiliza un archivo más pequeño o una URL HTTPS.", 413

sections = {"conceptos": "Conceptos", "portafolio": "Portafolio", "experiencias": "Experiencias"}

with closing(database()) as conn, conn:
    conn.execute("CREATE TABLE IF NOT EXISTS catalog (id INTEGER PRIMARY KEY, section TEXT NOT NULL, position INTEGER NOT NULL, revision INTEGER NOT NULL, content TEXT NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS imports (name TEXT PRIMARY KEY)")
    if conn.execute("INSERT OR IGNORE INTO imports VALUES ('catalogos-2026')").rowcount:
        for section, records in json.loads(Path("catalogos.json").read_text()).items():
            for position, record in enumerate(records, 1):
                conn.execute("INSERT INTO catalog(section,position,revision,content) VALUES (?,?,0,?)",
                             (section, position, json.dumps(record, ensure_ascii=False)))

# Remove the specific original brochure pages requested for the public portfolio.
with closing(database()) as conn, conn:
    if conn.execute("INSERT OR IGNORE INTO imports VALUES ('portafolio-ajuste-2026')").rowcount:
        original_pages = {1: "PORTAFOLIO ARTÍSTICO", 3: "NUESTRAS COLECCIONES",
                          7: "ARQUITECTURA ESCÉNICA", 8: "NUESTROS CLIENTES",
                          11: "CONECTA CON NOSOTROS"}
        rows = conn.execute("SELECT id, position, content FROM catalog WHERE section='portafolio'").fetchall()
        for record_id, position, raw in rows:
            if json.loads(raw).get("title", "").strip() == original_pages.get(position):
                conn.execute("DELETE FROM catalog WHERE id=?", (record_id,))

concept_categories = {"Oriental Mystic":"Culturas y tradiciones","Alma Africana":"Culturas y tradiciones","Mexicano":"Culturas y tradiciones","Egipcio":"Culturas y tradiciones","Carnaval de Mascaras (Venecia)":"Carnavales","Carnaval de Río (Samba)":"Carnavales","Carnaval de Barranquilla":"Carnavales","Carnaval de las Flores":"Carnavales","Las Vegas":"Espectáculo y cabaret","Mouling Rouge":"Espectáculo y cabaret","Gogo Dancers":"Espectáculo y cabaret","Sexy Style":"Espectáculo y cabaret","Cabaret":"Espectáculo y cabaret","Burlesque":"Espectáculo y cabaret","Charleston (Años 40s)":"Épocas","Rock and roll (Años 60s)":"Épocas","Disco (Años 70s)":"Épocas","Old West (Vaqueras)":"Épocas","Tulum Prestige":"Lujo y elegancia","Golden Luxe":"Lujo y elegancia","White Sensation":"Lujo y elegancia","Luxury Velvet":"Lujo y elegancia","Neón Party":"Fiesta y música","Festival Electrónico (Coachella)":"Fiesta y música","Tropical (Salsa, Bachata, Urbano)":"Fiesta y música","Elementum (Aire)":"Naturaleza y fantasía","Elementum (Agua)":"Naturaleza y fantasía","Elementum (Tierra)":"Naturaleza y fantasía","Elementum (Fuego)":"Naturaleza y fantasía","Tribal Spirit":"Naturaleza y fantasía","Hadas":"Naturaleza y fantasía","Baywatch":"Naturaleza y fantasía","Paraíso Tropical":"Naturaleza y fantasía","Galáctico":"Fantasía y temporadas","Circus":"Fantasía y temporadas","Halloween":"Fantasía y temporadas","Navidad":"Fantasía y temporadas","Futbolera (Sport heritage)":"Deportes"}

def catalog_rows(section):
    with closing(database()) as conn:
        rows = conn.execute("SELECT id,position,revision,content FROM catalog WHERE section=? ORDER BY position,id", (section,)).fetchall()
    records = [dict(json.loads(raw), id=key, position=position, revision=revision) for key,position,revision,raw in rows]
    if section == "conceptos":
        for record in records:
            record["category"] = record.get("category") or concept_categories.get(record.get("title"), "Otros")
    return records

page_descriptions = {
    "conceptos": "Explora las temáticas, el vestuario y los espectáculos de High Level Producciones para eventos.",
    "portafolio": "Conoce el portafolio artístico de High Level Producciones, con colecciones, performances y producción escénica.",
    "experiencias": "Mira eventos producidos por High Level Producciones y conoce las experiencias de sus clientes.",
    "contacto": "Solicita una cotización para tu evento con High Level Producciones. Cuéntanos qué tienes en mente.",
}


@app.get("/sitemap.xml")
def sitemap():
    entries = Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    paths = [url_for("home"), *(url_for("module_page", section=section) for section in page_descriptions)]
    for path in paths:
        SubElement(SubElement(entries, "url"), "loc").text = public_origin + path
    return Response(tostring(entries, encoding="utf-8", xml_declaration=True), mimetype="application/xml")


@app.get("/robots.txt")
def robots():
    return Response(f"User-agent: *\nDisallow: /admin\nSitemap: {public_origin}/sitemap.xml\n",
                    mimetype="text/plain")


def render_module(section, **context):
    return render_template("module.html", section=section, sections=sections,
                           records=catalog_rows(section), values=current()[1],
                           page_description=page_descriptions[section],
                           canonical=public_origin + url_for("module_page", section=section), **context)


@app.get("/<any(conceptos,portafolio,experiencias,contacto):section>")
def module_page(section):
    if section == "contacto":
        return render_module(section, lead_token=uuid4().hex,
                             lead_sent=session.pop("lead_sent", False))
    return render_module(section)


@app.post("/contacto/solicitud")
def submit_lead():
    request.max_content_length = 32 * 1024
    verify_csrf()
    limits = {"name": 120, "email": 254, "phone": 40, "city": 120,
              "event_date": 10, "message": 2000}
    lead = {key: request.form.get(key, "").strip() for key in limits}
    token = request.form.get("submission", "")
    error = None
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        abort(400)
    if any(len(lead[key]) > limit for key, limit in limits.items()):
        error = "Uno de los campos supera la longitud permitida."
    elif not lead["name"] or not lead["message"]:
        error = "Escribe tu nombre y cuéntanos sobre el evento."
    elif not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", lead["email"]):
        error = "Escribe un correo electrónico válido."
    elif request.form.get("permission") != "yes":
        error = "Autoriza el contacto para poder responder a tu solicitud."
    if not error and lead["event_date"]:
        try:
            event_date = date.fromisoformat(lead["event_date"])
            if event_date.isoformat() != lead["event_date"]:
                raise ValueError
        except ValueError:
            error = "Selecciona una fecha de evento válida."
    if error:
        return render_module("contacto", lead=lead, lead_token=token, lead_error=error,
                             lead_permission=request.form.get("permission") == "yes"), 400
    wait = reserve_request("lead", 8, 10 * 60)
    if wait:
        return render_module("contacto", lead=lead, lead_token=token, lead_permission=True,
                             lead_error="Se alcanzó el límite de envíos. Intenta de nuevo en unos minutos."), 429, {"Retry-After": str(wait)}
    if not request.form.get("company_website"):
        with closing(database()) as conn, conn:
            inserted = conn.execute("""
                INSERT INTO leads (submission, name, email, phone, city, event_date, message)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(submission) DO NOTHING
            """, (token, *lead.values()))
            if inserted.rowcount and mail_config():
                conn.execute("INSERT INTO lead_mail VALUES (?, ?)", (token, int(time.time())))
    session["lead_sent"] = True
    return redirect(url_for("module_page", section="contacto", _anchor="solicitud"), code=303)


lead_statuses = {"nueva": "Nueva", "contactada": "Contactada", "cerrada": "Cerrada"}


@app.post("/admin/solicitudes/<int:lead_id>/estado")
def update_lead_status(lead_id):
    if not session.get("admin"):
        abort(401)
    verify_csrf()
    status = request.form.get("status")
    if status not in lead_statuses:
        abort(400)
    with closing(database()) as conn, conn:
        result = conn.execute("""
            INSERT INTO lead_followup (lead_id, status)
            SELECT id, ? FROM leads WHERE id = ?
            ON CONFLICT(lead_id) DO UPDATE SET status = excluded.status
        """, (status, lead_id))
        if not result.rowcount:
            abort(404)
    return redirect(url_for("lead_inbox", estado=request.form.get("filter") or None), code=303)


@app.get("/admin/solicitudes")
def lead_inbox():
    if not session.get("admin"):
        return redirect(url_for("editor"))
    before = request.args.get("antes", type=int)
    status = request.args.get("estado")
    if status not in lead_statuses:
        status = None
    with closing(database()) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT id, created_at, name, email, phone, city, event_date, message,
                   COALESCE(status, 'nueva') AS current_status
            FROM leads LEFT JOIN lead_followup ON lead_id = leads.id
            WHERE (? IS NULL OR id < ?)
              AND (? IS NULL OR COALESCE(status, 'nueva') = ?)
            ORDER BY id DESC LIMIT 51
        """, (before, before, status, status)).fetchall()
    if before is None and status in (None, "nueva") and rows:
        session["lead_seen_id"] = max(session.get("lead_seen_id", 0), rows[0]["id"])
    return render_template("lead-inbox.html", leads=rows[:50], status_filter=status,
                           lead_statuses=lead_statuses, csrf=csrf(), email_enabled=bool(mail_config()),
                           next_page=rows[49]["id"] if len(rows) > 50 else None)

@app.get("/admin/solicitudes/nuevas")
def new_leads():
    if not session.get("admin"):
        abort(401)
    with closing(database()) as conn:
        count, latest = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM leads WHERE id > ?",
            (session.get("lead_seen_id", 0),),
        ).fetchone()
    return {"count": count, "latest": latest}


@app.get("/admin/solicitudes/respaldo")
def download_backup():
    if not session.get("admin"):
        abort(401)
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / "contenido.sqlite"
        with closing(database()) as source, closing(sqlite3.connect(snapshot)) as target:
            source.backup(target)
            with target:
                target.execute("PRAGMA secure_delete=ON")
                target.execute("DELETE FROM request_limits")
                target.execute("DELETE FROM lead_mail")
            records = target.execute("SELECT content, 1 FROM page UNION ALL SELECT content, 0 FROM catalog")
            referenced = set()
            for raw, is_page in records:
                keys = [key for key, spec in schema.items() if spec["kind"] in ("media", "link")] if is_page else ("photos", "video", "button_url")
                record = json.loads(raw)
                for key in keys:
                    value = record.get(key)
                    candidates = value if isinstance(value, list) else [value]
                    for url in candidates:
                        if isinstance(url, str) and url.startswith("/archivos/"):
                            name = urlsplit(url).path.removeprefix("/archivos/")
                            if name and name == Path(name).name and name not in (".", ".."):
                                referenced.add(name)
        bundle = Path(directory) / "hl-contenido.zip"
        with zipfile.ZipFile(bundle, mode="w") as archive:
            archive.write(snapshot, "contenido.sqlite", compress_type=zipfile.ZIP_DEFLATED)
            for name in sorted(referenced):
                source_file = files / name
                if not source_file.is_file():
                    abort(409, "Falta un archivo del contenido. Revisa los archivos publicados antes de descargar el respaldo.")
                archive.write(source_file, f"archivos/{name}")
        download = bundle.open("rb")
        try:
            return send_file(download, as_attachment=True, mimetype="application/zip",
                             download_name=f"hl-contenido-{date.today().isoformat()}.zip")
        except Exception:
            download.close()
            raise


def catalog_editor(section):
    if section not in sections:
        abort(404)
    rows = catalog_rows(section)
    key = request.args.get("ficha", "")
    record = next((item for item in rows if str(item["id"]) == key), None)
    if key and key != "nueva" and record is None:
        abort(404)
    entry = record or dict(title="", description="", photos=[], video="", quote="", client="", position=max((item["position"] for item in rows), default=0)+1, revision=0)
    def form(error=None, status=200):
        return render_template("catalog-editor.html", rows=rows, entry=entry, key=key, section=section,
                               sections=sections, csrf=csrf(), error=error), status
    if request.method == "GET":
        return form()
    verify_csrf()
    if not key:
        abort(400)
    previous = request.form.get("revision", type=int)
    staged = None
    saved = []
    try:
        with closing(database()) as conn, conn:
            if request.form.get("accion") == "eliminar" and record:
                result = conn.execute("DELETE FROM catalog WHERE id=? AND section=? AND revision=?", (record["id"], section, previous))
            else:
                entry = {name: request.form.get(name, "").strip() for name in ("title","description","video","quote","client","button_text","button_url","category")}
                entry.update(position=request.form.get("position", type=int), revision=previous,
                             photos=[url.strip() for url in request.form.get("photos","").splitlines() if url.strip()])
                if not entry["title"] or not entry["position"] or not 1 <= entry["position"] <= 999999:
                    raise ValueError("Completa el nombre y el orden de la ficha.")
                if "photo_alt" in request.form:
                    entry["photo_alt"] = [line.strip()[:300] for line in request.form["photo_alt"].splitlines()]
                elif record:
                    entry["photo_alt"] = record.get("photo_alt", [])
                for url in entry["photos"]:
                    validate_url(url, "media")
                if entry["video"]:
                    validate_url(entry["video"], "media")
                if entry["button_url"]:
                    validate_url(entry["button_url"], "link")
                for field in ("photos_file","video_file"):
                    for upload in request.files.getlist(field):
                        if not upload.filename:
                            continue
                        filename = store_file(upload, "media")
                        is_video = filename.endswith((".mp4",".webm"))
                        if is_video != (field == "video_file"):
                            raise ValueError("Selecciona fotos en la galería o un MP4 o WebM en el campo de video.")
                        saved.append(files / filename)
                        upload.save(saved[-1])
                        if is_video:
                            entry["video"] = "/archivos/" + filename
                        else:
                            entry["photos"].append("/archivos/" + filename)
                if section == "experiencias" and request.form.get("carga"):
                    staged, total = pending_video(request.form["carga"])
                    if not staged.is_file() or staged.stat().st_size != total:
                        raise ValueError("El video está incompleto. Vuelve a seleccionarlo.")
                    with staged.open("rb") as stream:
                        ext = video_extension(stream.read(32))
                    target = files / (uuid4().hex + "." + ext)
                    os.link(staged, target)
                    saved.append(target)
                    entry["video"] = "/archivos/" + target.name
                raw = json.dumps({k:v for k,v in entry.items() if k not in ("revision","position")}, ensure_ascii=False)
                if record:
                    result = conn.execute("UPDATE catalog SET content=?,position=?,revision=revision+1 WHERE id=? AND section=? AND revision=?",
                                          (raw, entry["position"], record["id"], section, previous))
                else:
                    result = conn.execute("INSERT INTO catalog (section,position,revision,content) VALUES (?,?,0,?)", (section,entry["position"],raw))
            if result.rowcount != 1:
                abort(409, "Otra sesión modificó la ficha. Recarga el editor.")
    except Exception as error:
        for target in saved:
            target.unlink(missing_ok=True)
        if isinstance(error, ValueError):
            return form(str(error), 400)
        raise
    if staged:
        staged.unlink(missing_ok=True)
    if request.args.get("en_pagina") == "1":
        return redirect(url_for("editor", en_pagina=1, guardado=1), code=303)
    return redirect("/admin?modulo=" + section, code=303)

partial_videos = data / "cargas-video"
partial_videos.mkdir(exist_ok=True)
chunk_size = 4 * 1024 * 1024

def pending_video(token):
    if not re.fullmatch(r"[0-9a-f]{32}-[1-9][0-9]{0,18}", token):
        abort(400)
    return partial_videos / token, int(token.split("-")[1])

def video_extension(header):
    if header[4:8] == b"ftyp" and header[8:12] in (b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ", b"dash", b"MSNV"):
        return "mp4"
    if header.startswith(bytes.fromhex("1a45dfa3")):
        return "webm"
    raise ValueError("Selecciona un video MP4 o WebM.")

def receive_video_chunk():
    if request.method != "POST":
        abort(405)
    if not session.get("csrf") or not hmac.compare_digest(request.headers.get("X-CSRF-Token",""), session["csrf"]):
        abort(403)
    target, total = pending_video(request.args.get("carga",""))
    offset = request.args.get("offset", type=int)
    length = request.content_length
    if offset is None or offset < 0 or not length or length > chunk_size or offset + length > total:
        abort(400)
    block = request.get_data(cache=False)
    if len(block) != length:
        abort(400)
    if offset == 0:
        try:
            video_extension(block[:32])
        except ValueError as error:
            return str(error), 415
        cutoff = time.time() - 48 * 3600
        for partial in partial_videos.iterdir():
            try:
                if partial.stat().st_mtime < cutoff:
                    partial.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
    elif not target.is_file():
        return "La carga ha caducado. Selecciona nuevamente el archivo.", 410
    try:
        with target.open("a+b", buffering=0) as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            size = stream.seek(0, os.SEEK_END)
            if size == offset:
                try:
                    if stream.write(block) != length:
                        raise OSError(errno.ENOSPC, "Almacenamiento insuficiente")
                except OSError:
                    stream.truncate(offset)
                    raise
                size += length
            elif size < offset or size < offset + length:
                abort(409)
    except OSError as error:
        if error.errno in (errno.ENOSPC, errno.EDQUOT):
            return "El almacenamiento del sitio está lleno.", 507
        raise
    return {"offset": size}
