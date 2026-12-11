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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unicodedata import combining, normalize
from urllib.parse import urljoin, urlsplit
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
public_origin = os.getenv("HL_PUBLIC_URL", "https://hlproducciones.com").rstrip("/")
schema = json.loads(Path("fields.json").read_text())
defaults = {key: field["default"] for key, field in schema.items()}
editorial = json.loads(Path("editorial.json").read_text(encoding="utf-8"))
concept_uses = {"apertura": "Apertura", "recepcion": "Recepción", "pista": "Abrir la pista"}

legacy_links = {"f5":"#inicio","f7":"#inicio","f9":"#conceptos","f11":"#experiencias","f13":"#contacto","f22":"/media/portafolio.pdf","f30":"https://wa.me/573024646764?text=Quiero%20consultar%20por%20Golden%20Luxe","f32":"https://wa.me/573024646764?text=Quiero%20consultar%20por%20White%20Sensation","f34":"/media/conceptos.pdf"}

media_formats = {"f2": "f4", "f19": "f21", "f24": "f26", "f27": "f29"}

def database():
    return sqlite3.connect(data / "contenido.sqlite", timeout=15)

lead_statuses = {
    "nueva": "Nueva",
    "contactada": "Contactada",
    "cotizada": "Cotización enviada",
    "ganada": "Evento confirmado",
    "no_concretada": "No concretada",
    "cerrada": "Cerrada (histórica)",
}
event_types = {
    "empresarial": "Evento empresarial",
    "social": "Celebración social",
    "escenico": "Evento artístico o escénico",
    "otro": "Otro evento",
}
contact_channels = {"whatsapp": "WhatsApp", "email": "Correo electrónico"}
campaign_fields = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term")


def create_lead_followup(conn, table):
    # Table names come from the two literals in the migration below.
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            lead_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL CHECK (status IN
                ('nueva', 'contactada', 'cotizada', 'ganada', 'no_concretada', 'cerrada')),
            note TEXT NOT NULL DEFAULT '',
            contacted_on TEXT NOT NULL DEFAULT '',
            revision INTEGER NOT NULL DEFAULT 0,
            next_on TEXT NOT NULL DEFAULT '',
            quoted_at TEXT NOT NULL DEFAULT ''
        )
    """)


with closing(database()) as conn, conn:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("CREATE TABLE IF NOT EXISTS page (id INTEGER PRIMARY KEY, revision INTEGER, content TEXT)")
    conn.execute("INSERT OR IGNORE INTO page VALUES (1, 0, '{}')")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS request_limits (
            action TEXT NOT NULL, visitor TEXT NOT NULL, attempts INTEGER NOT NULL,
            expires INTEGER NOT NULL, PRIMARY KEY (action, visitor)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS request_limits_expires ON request_limits(expires)")
    create_lead_followup(conn, "lead_followup")
    legacy_followup = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'lead_followup'"
    ).fetchone()[0]
    if "'cotizada'" not in legacy_followup:
        columns = {column[1] for column in conn.execute("PRAGMA table_info(lead_followup)")}
        note = "note" if "note" in columns else "''"
        contacted = "contacted_on" if "contacted_on" in columns else "''"
        revision = "revision" if "revision" in columns else "0"
        create_lead_followup(conn, "lead_followup_v2")
        conn.execute(f"""
            INSERT INTO lead_followup_v2 (lead_id, status, note, contacted_on, revision)
            SELECT lead_id, status, {note}, {contacted}, {revision} FROM lead_followup
        """)
        conn.execute("DROP TABLE lead_followup")
        conn.execute("ALTER TABLE lead_followup_v2 RENAME TO lead_followup")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lead_source (
            lead_id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL,
            section TEXT NOT NULL, title TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS card_metrics (
            day TEXT NOT NULL, card_id INTEGER NOT NULL, section TEXT NOT NULL, title TEXT NOT NULL,
            views INTEGER NOT NULL DEFAULT 0, clicks INTEGER NOT NULL DEFAULT 0,
            submissions INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, card_id, section)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS whatsapp_clicks (
            day TEXT NOT NULL, card_id INTEGER NOT NULL, section TEXT NOT NULL, title TEXT NOT NULL,
            utm_source TEXT NOT NULL, utm_medium TEXT NOT NULL, utm_campaign TEXT NOT NULL,
            utm_content TEXT NOT NULL, utm_term TEXT NOT NULL, clicks INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, card_id, section, utm_source, utm_medium, utm_campaign, utm_content, utm_term)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS publication_history (
            id INTEGER PRIMARY KEY, scope TEXT NOT NULL, section TEXT NOT NULL,
            target INTEGER NOT NULL, revision INTEGER NOT NULL, label TEXT NOT NULL,
            snapshot TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS publication_target ON publication_history(scope, target)")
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
    lead_columns = {column[1] for column in conn.execute("PRAGMA table_info(leads)")}
    for column in ("channel", "event_type", *campaign_fields):
        if column not in lead_columns:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")


def current():
    with closing(database()) as conn:
        revision, raw = conn.execute("SELECT revision,content FROM page WHERE id=1").fetchone()
    content = json.loads(raw)
    if content.get("f2") == "/media/marca.webp":
        content.pop("f2")
    previous_defaults = {
        "f10": ("Conceptos",),
        "f37": ("Experiencias",),
        "f55": ("Cuéntanos la fecha, la ciudad y lo que imaginas para tu evento.",
                "Comparte los datos básicos de tu evento y elige cómo prefieres que te contactemos."),
        "f17": ("Una experiencia\nfuera de lo común.",),
        "f18": ("Performance, vestuario y producción\npara eventos memorables.",
                "Shows y performances temáticos para eventos empresariales, celebraciones y grandes escenarios en Medellín y municipios cercanos."),
        "f15": ("https://wa.me/573024646764?text=Hola%2C%20quiero%20cotizar%20un%20evento.",),
        "f53": ("High Level Producciones. Performance, vestuario y producción escénica para eventos. Explora nuestros conceptos y cotiza tu evento.",),
    }
    for key, old in previous_defaults.items():
        if content.get(key) in old:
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

for source, variants in variant_sources.items():
    with Image.open(Path("public" + source)) as image:
        variants.append(f"{source} {image.width}w")

app.jinja_env.globals["photo_srcset"] = lambda url: ", ".join(variant_sources.get(url, ()))


@app.template_global()
def photo_frame_style(record, url):
    frame = record.get("photo_frames", {}).get(url)
    if not frame:
        return ""
    return f"--photo-fit: {frame['fit']}; --photo-x: {frame['x']}%; --photo-y: {frame['y']}%;"

def campaign_tags(values):
    return {
        field: "".join(char for char in values.get(field, "")[:120] if char.isprintable()).strip()
        for field in campaign_fields
    }


@app.before_request
def remember_campaign():
    if request.method == "GET" and request.endpoint in ("home", "module_page", "business_events"):
        tags = campaign_tags(request.args)
        if any(tags.values()):
            session["campaign"] = tags


@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    embedded = request.path == "/admin" and request.args.get("en_pagina") == "1"
    response.headers["X-Frame-Options"] = "SAMEORIGIN" if embedded else "DENY"
    if embedded:
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    if request.path.startswith("/admin") or request.endpoint in ("home", "module_page", "business_events", "submit_lead", "catalog_activity"):
        response.headers["Cache-Control"] = "no-store"
    return response

@app.get("/")
def home():
    return render_template("home.html", values=current()[1],
                           featured={row["title"].casefold(): row for row in catalog_rows("conceptos")},
                           canonical=public_origin + url_for("home"))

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
            lead_id = request.args.get("solicitud", type=int)
            if lead_id is not None:
                return redirect(url_for("lead_inbox", solicitud=lead_id), code=303)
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
    original = values.copy()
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
            changed_groups = {spec["group"] for key, spec in schema.items()
                              if candidate.get(key) != original.get(key)}
            for changed_group in sorted(changed_groups):
                archive_page(conn, changed_group, previous, original)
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
            record.setdefault("uses", [key for key, titles in editorial["uses"].items() if record["title"] in titles])
    return records

def is_portfolio_cta(record):
    return record["title"].strip().casefold() == "agenda tu experiencia"


def search_text(value):
    return "".join(char for char in normalize("NFD", value.casefold()) if not combining(char))


def next_catalog_id(conn):
    next_id, = conn.execute("""
        SELECT COALESCE(MAX(id), 0) + 1 FROM (
            SELECT MAX(id) AS id FROM catalog
            UNION ALL SELECT MAX(target) FROM publication_history WHERE scope='card'
        )
    """).fetchone()
    return next_id


def linked_catalog_cards():
    return [dict(row, section=section) for section in ("conceptos", "portafolio")
            for row in catalog_rows(section)]


page_descriptions = {
    "conceptos": "Explora las temáticas, el vestuario y los espectáculos de High Level Producciones para eventos.",
    "portafolio": "Conoce el portafolio artístico de High Level Producciones, con colecciones, performances y producción escénica.",
    "experiencias": "Explora propuestas temáticas de High Level Producciones y conoce sus eventos realizados.",
    "contacto": "Solicita una cotización para tu evento con High Level Producciones. Cuéntanos qué tienes en mente.",
}


@app.get("/sitemap.xml")
def sitemap():
    entries = Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    paths = [url_for("home"), url_for("business_events"),
             *(url_for("module_page", section=section) for section in page_descriptions)]
    for section in sections:
        paths.extend(url_for("module_page", section=section, ficha=card["id"]) for card in catalog_rows(section)
                     if section != "portafolio" or not is_portfolio_cta(card))
    for path in paths:
        SubElement(SubElement(entries, "url"), "loc").text = public_origin + path
    return Response(tostring(entries, encoding="utf-8", xml_declaration=True), mimetype="application/xml")


@app.get("/robots.txt")
def robots():
    return Response(f"User-agent: *\nDisallow: /admin\nSitemap: {public_origin}/sitemap.xml\n",
                    mimetype="text/plain")


def card_reference(conn, value):
    if not re.fullmatch(r"[1-9][0-9]{0,14}", str(value)):
        return None
    row = conn.execute("SELECT id, section, content FROM catalog WHERE id = ?", (int(value),)).fetchone()
    if row is None or row[1] not in sections:
        return None
    return dict(json.loads(row[2]), id=row[0], section=row[1])


metric_events = {"view": "views", "quote": "clicks", "submitted": "submissions"}


def record_metric(conn, card, event):
    column = metric_events[event]
    conn.execute(f"""
        INSERT INTO card_metrics (day, card_id, section, title, {column})
        VALUES (date('now'), ?, ?, ?, 1)
        ON CONFLICT(day, card_id, section) DO UPDATE
        SET {column} = {column} + 1, title = excluded.title
    """, (card["id"], card["section"], card["title"]))


@app.post("/catalogo/actividad")
def catalog_activity():
    # Ignore cross-site browser requests and keep the aggregate free of visitor identifiers.
    if request.headers.get("Sec-Fetch-Site") != "same-origin":
        return "", 204
    request.max_content_length = 1024
    event = request.form.get("evento")
    if event not in ("view", "quote", "whatsapp"):
        return "", 204
    if reserve_request("catalog_metrics", 120, 60):
        return "", 204
    with closing(database()) as conn, conn:
        reference = request.form.get("ficha")
        card = card_reference(conn, reference) if reference else None
        if event == "whatsapp" and (card or not reference):
            origin = (card["id"], card["section"], card["title"]) if card else (0, "", "")
            tags = campaign_tags(session.get("campaign", {}))
            conn.execute("""
                INSERT INTO whatsapp_clicks
                    (day, card_id, section, title, utm_source, utm_medium, utm_campaign, utm_content, utm_term, clicks)
                VALUES (date('now'), ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(day, card_id, section, utm_source, utm_medium, utm_campaign, utm_content, utm_term)
                DO UPDATE SET clicks = clicks + 1, title = excluded.title
            """, (*origin, *tags.values()))
        elif card:
            record_metric(conn, card, event)
    return "", 204


def render_module(section, **context):
    card = context.get("selected_card")
    path = url_for("module_page", section=section, ficha=card["id"] if card else None)
    description = (card.get("description") or card.get("includes") or "").strip() if card else ""
    photos = (card.get("photos") or []) if card else []
    records = catalog_rows(section) if section != "contacto" and not card else []
    proposals = []
    portfolio_cta = section == "portafolio" and any(is_portfolio_cta(row) for row in records)
    if portfolio_cta:
        records = [row for row in records if not is_portfolio_cta(row)]
    if section == "experiencias":
        proposals = [row for row in records if row.get("experience_kind") == "propuesta"]
        records = [row for row in records if row.get("experience_kind") != "propuesta"]
    categories = []
    category = query = use = ""
    if section == "conceptos" and not card:
        categories = sorted({row["category"] for row in records})
        requested_category = request.args.get("categoria", "")
        category = requested_category if requested_category in categories else ""
        requested_use = request.args.get("uso", "")
        use = requested_use if requested_use in concept_uses else ""
        query = request.args.get("q", "")[:100].strip()
        terms = search_text(query).split()
        records = [
            row for row in records if (not category or row["category"] == category)
            and (not use or use in row["uses"])
            and all(term in search_text(row["title"]) for term in terms)
        ]
    related_ids = card.get("related_cards", []) if card else []
    related = [item for item in linked_catalog_cards() if item["id"] in related_ids] if related_ids else []
    return render_template("module.html", section=section, sections=sections,
                           records=records, values=current()[1], event_types=event_types,
                           contact_channels=contact_channels, categories=categories, category=category,
                           query=query, use=use, concept_uses=concept_uses,
                           related=related, proposals=proposals, portfolio_cta=portfolio_cta,
                           page_description=(description[:160] or page_descriptions[section]),
                           canonical=public_origin + path, share_url=public_origin + path,
                           share_image=urljoin(public_origin + "/", photos[0] if photos else "/media/logo-hl-2026.png"),
                           **context)


@app.get("/<any(conceptos,portafolio,experiencias,contacto):section>")
def module_page(section):
    reference = request.args.get("ficha")
    card = None
    if reference:
        with closing(database()) as conn:
            card = card_reference(conn, reference)
    if section == "contacto":
        kind = request.args.get("tipo")
        if kind not in event_types and card:
            kind = card.get("event_type")
        return render_module(section, lead_token=uuid4().hex, source_card=card,
                             lead={"event_type": kind} if kind in event_types else {},
                             lead_sent=session.pop("lead_sent", False))
    if reference and (card is None or card["section"] != section):
        abort(404)
    if card and section == "conceptos":
        card["category"] = card.get("category") or concept_categories.get(card["title"], "Otros")
    return render_module(section, selected_card=card)


@app.get("/eventos-empresariales")
def business_events():
    by_title = {row["title"].casefold(): row for row in catalog_rows("conceptos")}
    concepts = [by_title[title] for title in ("golden luxe", "white sensation", "luxury velvet") if title in by_title]
    cases = [
        row for row in catalog_rows("experiencias")
        if row.get("event_type") == "empresarial" and row.get("experience_kind") != "propuesta"
        and (row.get("photos") or row.get("video")) and row.get("showcase", True)
    ]
    return render_template("business-events.html", values=current()[1], concepts=concepts,
                           cases=cases, event_types=event_types,
                           canonical=public_origin + url_for("business_events"))


def whatsapp_contact(value):
    digits = re.sub(r"\D", "", value)
    if re.fullmatch(r"3[0-9]{9}", digits):
        digits = "57" + digits
    return f"https://wa.me/{digits}" if len(digits) >= 10 else None


app.jinja_env.globals["whatsapp_contact"] = whatsapp_contact


def valid_date(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


@app.post("/contacto/solicitud")
def submit_lead():
    request.max_content_length = 32 * 1024
    verify_csrf()
    limits = {"name": 120, "email": 254, "phone": 40, "city": 120,
              "event_date": 10, "message": 2000, "channel": 12, "event_type": 16}
    lead = {key: request.form.get(key, "").strip() for key in limits}
    token = request.form.get("submission", "")
    with closing(database()) as conn:
        source_card = card_reference(conn, request.form.get("ficha"))
    error = None
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        abort(400)
    if any(len(lead[key]) > limit for key, limit in limits.items()):
        error = "Uno de los campos supera la longitud permitida."
    elif not lead["name"] or not lead["city"] or lead["event_type"] not in event_types:
        error = "Completa tu nombre, la ciudad y el tipo de evento."
    elif lead["channel"] not in contact_channels:
        error = "Selecciona cómo quieres que te contactemos."
    elif lead["channel"] == "email" and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", lead["email"]):
        error = "Escribe un correo electrónico válido."
    elif lead["channel"] == "whatsapp" and not re.fullmatch(
        r"[0-9]{7,15}", re.sub(r"[ +().-]", "", lead["phone"])
    ):
        error = "Escribe un número de WhatsApp válido."
    elif request.form.get("permission") != "yes":
        error = "Autoriza el contacto para poder responder a tu solicitud."
    elif lead["event_date"] and not valid_date(lead["event_date"]):
        error = "Selecciona una fecha de evento válida."
    permitted = request.form.get("permission") == "yes"
    if error:
        return render_module("contacto", lead=lead, lead_token=token, lead_error=error,
                             source_card=source_card, lead_permission=permitted), 400
    wait = reserve_request("lead", 8, 10 * 60)
    if wait:
        return render_module("contacto", lead=lead, lead_token=token, lead_permission=permitted,
                             source_card=source_card,
                             lead_error="Se alcanzó el límite de envíos. Intenta de nuevo en unos minutos."), 429, {"Retry-After": str(wait)}
    if not request.form.get("company_website"):
        unused_channel = "phone" if lead["channel"] == "email" else "email"
        lead[unused_channel] = ""
        tags = campaign_tags(session.get("campaign", {}))
        with closing(database()) as conn, conn:
            inserted = conn.execute("""
                INSERT INTO leads (submission, name, email, phone, city, event_date, message,
                                   channel, event_type, utm_source, utm_medium, utm_campaign,
                                   utm_content, utm_term)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(submission) DO NOTHING
            """, (token, *lead.values(), *tags.values()))
            if inserted.rowcount:
                if source_card:
                    conn.execute("INSERT INTO lead_source VALUES (?, ?, ?, ?)",
                                 (inserted.lastrowid, source_card["id"], source_card["section"], source_card["title"]))
                    record_metric(conn, source_card, "submitted")
                if mail_config():
                    conn.execute("INSERT INTO lead_mail VALUES (?, ?)", (token, int(time.time())))
    session["lead_sent"] = True
    return redirect(url_for("module_page", section="contacto", _anchor="solicitud"), code=303)


@app.post("/admin/solicitudes/<int:lead_id>/estado")
def update_lead_status(lead_id):
    if not session.get("admin"):
        abort(401)
    verify_csrf()
    status = request.form.get("status")
    note = request.form.get("note", "").strip()
    contacted_on = request.form.get("contacted_on", "").strip()
    next_on = request.form.get("next_on", "").strip()
    revision = request.form.get("revision", type=int)
    if status not in lead_statuses or len(note) > 2000:
        abort(400, "Revisa el estado y la longitud de la nota.")
    if any(value and not valid_date(value) for value in (contacted_on, next_on)):
        abort(400, "Selecciona una fecha válida.")
    if lead_id > 2 ** 53 - 1:
        abort(404)
    with closing(database()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM leads WHERE id = ?", (lead_id,)).fetchone():
            abort(404)
        stored = conn.execute(
            "SELECT revision, note, contacted_on, next_on FROM lead_followup WHERE lead_id = ?", (lead_id,)
        ).fetchone()
        if revision is not None and revision != (stored[0] if stored else 0):
            abort(409, "Otra sesión actualizó esta solicitud. Recarga la bandeja antes de guardar.")
        if stored and "note" not in request.form:
            note = stored[1]
        if stored and "contacted_on" not in request.form:
            contacted_on = stored[2]
        if stored and "next_on" not in request.form:
            next_on = stored[3]
        quoted_at = datetime.now(timezone.utc).isoformat(timespec="seconds") if status == "cotizada" else ""
        conn.execute("""
            INSERT INTO lead_followup (lead_id, status, note, contacted_on, revision, next_on, quoted_at)
            VALUES (?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(lead_id) DO UPDATE SET status = excluded.status, note = excluded.note,
                contacted_on = excluded.contacted_on, revision = revision + 1, next_on = excluded.next_on,
                quoted_at = COALESCE(NULLIF(lead_followup.quoted_at, ''), excluded.quoted_at)
        """, (lead_id, status, note, contacted_on, next_on, quoted_at))
    if request.form.get("view") == "solicitud":
        return redirect(url_for("lead_inbox", solicitud=lead_id), code=303)
    return redirect(url_for("lead_inbox", estado=request.form.get("filter") or None,
                            orden=request.form.get("order") or None,
                            seguimiento=request.form.get("due_filter") or None), code=303)


@app.get("/admin/solicitudes")
def lead_inbox():
    lead_id = request.args.get("solicitud", type=int)
    if "solicitud" in request.args and (lead_id is None or not 0 < lead_id <= 2 ** 53 - 1):
        abort(404)
    if not session.get("admin"):
        return redirect(url_for("editor", solicitud=lead_id))
    cursor = request.args.get("antes", type=int)
    if cursor is not None and not 0 < cursor <= 2 ** 53 - 1:
        abort(400)
    status = request.args.get("estado")
    if status not in lead_statuses:
        status = None
    oldest = request.args.get("orden") == "antiguas"
    due_only = request.args.get("seguimiento") == "pendiente"
    today = datetime.now(timezone(timedelta(hours=-5))).date().isoformat()
    direction, sign = ("ASC", ">") if oldest else ("DESC", "<")
    with closing(database()) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(f"""
            SELECT leads.*, COALESCE(followup.status, 'nueva') AS current_status,
                   COALESCE(followup.revision, 0) AS followup_revision,
                   COALESCE(followup.note, '') AS note,
                   COALESCE(followup.contacted_on, '') AS contacted_on,
                   COALESCE(followup.next_on, '') AS next_on,
                   origin.card_id, origin.section AS source_section, origin.title AS source_title,
                   catalog.id AS live_card_id
            FROM leads
            LEFT JOIN lead_followup AS followup ON followup.lead_id = leads.id
            LEFT JOIN lead_source AS origin ON origin.lead_id = leads.id
            LEFT JOIN catalog ON catalog.id = origin.card_id AND catalog.section = origin.section
            WHERE (? IS NULL OR leads.id = ?)
              AND (? IS NULL OR leads.id {sign} ?)
              AND (? = 0 OR (
                  followup.status IN ('nueva', 'contactada', 'cotizada')
                  AND followup.next_on != '' AND followup.next_on <= ?
              ))
              AND (? IS NULL OR COALESCE(followup.status, 'nueva') = ?)
            ORDER BY leads.id {direction} LIMIT 51
        """, (lead_id, lead_id, cursor, cursor, due_only, today, status, status)).fetchall()
    if lead_id is not None and not rows:
        abort(404)
    if lead_id is None and cursor is None and not oldest and not due_only and status in (None, "nueva") and rows:
        session["lead_seen_id"] = max(session.get("lead_seen_id", 0), rows[0]["id"])
    return render_template("lead-inbox.html", leads=rows[:50], lead_id=lead_id, status_filter=status, oldest=oldest,
                           lead_statuses=lead_statuses, event_types=event_types, contact_channels=contact_channels,
                           due_only=due_only, today=today, csrf=csrf(), email_enabled=bool(mail_config()),
                           next_page=rows[49]["id"] if len(rows) > 50 else None)


@app.get("/admin/metricas")
def catalog_metrics():
    if not session.get("admin"):
        return redirect(url_for("editor"))
    days = request.args.get("dias", 30, type=int)
    if days not in (7, 30, 90):
        days = 30
    with closing(database()) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT metrics.card_id, metrics.section, catalog.id AS live_card_id,
                   COALESCE(json_extract(catalog.content, '$.title'), MAX(metrics.title)) AS title,
                   SUM(metrics.views) AS views, SUM(metrics.clicks) AS clicks,
                   SUM(metrics.submissions) AS submissions
            FROM card_metrics AS metrics
            LEFT JOIN catalog ON catalog.id = metrics.card_id AND catalog.section = metrics.section
            WHERE metrics.day >= date('now', ?)
            GROUP BY metrics.section, metrics.card_id
            ORDER BY submissions DESC, clicks DESC, views DESC, title
        """, (f"-{days - 1} days",)).fetchall()
        campaigns = conn.execute("""
            SELECT leads.utm_source, leads.utm_medium, leads.utm_campaign, leads.utm_content, leads.utm_term,
                   COUNT(*) AS submissions,
                   SUM(CASE WHEN followup.quoted_at <> '' THEN 1 ELSE 0 END) AS quotes,
                   SUM(CASE WHEN followup.status = 'ganada' THEN 1 ELSE 0 END) AS confirmed
            FROM leads LEFT JOIN lead_followup AS followup ON followup.lead_id = leads.id
            WHERE leads.created_at >= date('now', ?)
            GROUP BY leads.utm_source, leads.utm_medium, leads.utm_campaign, leads.utm_content, leads.utm_term
            ORDER BY submissions DESC, leads.utm_source, leads.utm_campaign, leads.utm_content
        """, (f"-{days - 1} days",)).fetchall()
        whatsapp = conn.execute("""
            SELECT activity.card_id, activity.section, catalog.id AS live_card_id,
                   COALESCE(json_extract(catalog.content, '$.title'), MAX(activity.title)) AS title,
                   activity.utm_source, activity.utm_medium, activity.utm_campaign,
                   activity.utm_content, activity.utm_term, SUM(activity.clicks) AS clicks
            FROM whatsapp_clicks AS activity
            LEFT JOIN catalog ON catalog.id = activity.card_id AND catalog.section = activity.section
            WHERE activity.day >= date('now', ?)
            GROUP BY activity.card_id, activity.section, activity.utm_source, activity.utm_medium,
                     activity.utm_campaign, activity.utm_content, activity.utm_term
            ORDER BY clicks DESC, title, activity.utm_campaign
        """, (f"-{days - 1} days",)).fetchall()
    totals = {column: sum(row[column] for row in rows) for column in metric_events.values()}
    return render_template("catalog-metrics.html", stats=rows, totals=totals, days=days,
                           sections=sections, campaigns=campaigns, whatsapp=whatsapp)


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


def archive_publication(conn, scope, section, target, revision, label, snapshot):
    conn.execute("""
        INSERT INTO publication_history (scope, section, target, revision, label, snapshot)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (scope, section, target, revision, label, json.dumps(snapshot, ensure_ascii=False)))


def archive_page(conn, group, revision, values):
    snapshot = {key: values[key] for key, spec in schema.items() if spec["group"] == group}
    archive_publication(conn, "page", group, 0, revision, group, snapshot)


def archive_card(conn, section, key, row):
    revision, position, raw = row
    content = json.loads(raw)
    archive_publication(conn, "card", section, key, revision, content["title"],
                        {"position": position, "content": content})


def seed_editorial():
    with closing(database()) as conn, conn:
        if not conn.execute("INSERT OR IGNORE INTO imports VALUES ('editorial-and-228')").rowcount:
            return
        rows = conn.execute("""
            SELECT id, revision, position, content FROM catalog
            WHERE section='conceptos' ORDER BY position, id
        """).fetchall()
        concepts = {}
        for key, revision, position, raw in rows:
            content = json.loads(raw)
            title = content["title"].strip().casefold()
            concepts.setdefault(title, (key, content, (revision, position, raw)))
        for title, details in editorial["concepts"].items():
            match = concepts.get(title.casefold())
            if not match:
                continue
            key, content, prior = match
            updates = {field: value for field, value in details.items() if not (content.get(field) or "").strip()}
            if updates:
                archive_card(conn, "conceptos", key, prior)
                content.update(updates)
                conn.execute("UPDATE catalog SET content=?, revision=revision+1 WHERE id=?",
                             (json.dumps(content, ensure_ascii=False), key))

        position, = conn.execute("SELECT COALESCE(MAX(position), 0) FROM catalog WHERE section='experiencias'").fetchone()
        for proposal in editorial["proposals"]:
            links = [concepts[title.casefold()] for title in proposal["concepts"] if title.casefold() in concepts]
            photo = next((row["photos"][0] for _, row, _ in links if row.get("photos")), "")
            if not photo:
                continue
            position += 1
            record = {
                "title": proposal["title"], "description": proposal["description"],
                "event_type": proposal["event_type"], "experience_kind": "propuesta",
                "related_cards": [key for key, _, _ in links], "showcase": False,
                "photos": [photo], "video": "", "quote": "", "client": "",
            }
            conn.execute("INSERT INTO catalog (id, section, position, revision, content) VALUES (?, 'experiencias', ?, 0, ?)",
                         (next_catalog_id(conn), position, json.dumps(record, ensure_ascii=False)))


seed_editorial()

# Clear the two repeated brochure introductions and keep a restorable version.
with closing(database()) as conn, conn:
    if conn.execute("INSERT OR IGNORE INTO imports VALUES ('conceptos-textos-and-230')").rowcount:
        repeated_intros = {
            "Conecta tu evento con la fuerza de la naturaleza, transformando tu espacio en una experiencia "
            "sensorial única, Creamos una puesta en escena basada en el elemento que elijas",
            "Elegancia absoluta, presencia escénica y lujo en cada detalle. Convierte tu evento en una referencia de "
            "sofisticación y alto nivel. Agenda hoy tu producción exclusiva",
        }
        rows = conn.execute("SELECT id, revision, position, content FROM catalog WHERE section='conceptos'").fetchall()
        for key, revision, position, raw in rows:
            content = json.loads(raw)
            if " ".join((content.get("description") or "").split()) in repeated_intros:
                archive_card(conn, "conceptos", key, (revision, position, raw))
                content["description"] = ""
                conn.execute("UPDATE catalog SET content=?, revision=revision+1 WHERE id=?",
                             (json.dumps(content, ensure_ascii=False), key))


# Refresh the original brochure copy without overwriting panel edits.
with closing(database()) as conn, conn:
    if conn.execute("INSERT OR IGNORE INTO imports VALUES ('catalogo-y-portafolio-and-231')").rowcount:
        page_revision, page_raw = conn.execute("SELECT revision, content FROM page WHERE id=1").fetchone()
        page_content = json.loads(page_raw)
        headline = " ".join((page_content.get("f17") or "").split())
        if headline == "Una experiencia inolvidable.":
            archive_page(conn, schema["f17"]["group"], page_revision, defaults | page_content)
            page_content["f17"] = defaults["f17"]
            conn.execute("UPDATE page SET content=?, revision=revision+1 WHERE id=1",
                         (json.dumps(page_content, ensure_ascii=False),))

        editorial_review = json.loads(Path("revision-editorial.json").read_text(encoding="utf-8"))
        rows = conn.execute("""
            SELECT id, section, revision, position, content FROM catalog
            WHERE section IN ('conceptos', 'portafolio')
        """).fetchall()
        for key, section, revision, position, raw in rows:
            content = json.loads(raw)
            title = " ".join(content["title"].split())
            updates = {}
            if section == "conceptos":
                review = editorial_review["concepts"].get(title)
                description = " ".join((content.get("description") or "").split())
                if review and description == review["before"]:
                    updates["description"] = review["after"]
            else:
                title_update = editorial_review["portfolio"].get(title.upper())
                if title_update and title_update != content["title"]:
                    updates["title"] = title_update

            if updates:
                archive_card(conn, section, key, (revision, position, raw))
                content.update(updates)
                conn.execute("UPDATE catalog SET content=?, revision=revision+1 WHERE id=?",
                             (json.dumps(content, ensure_ascii=False), key))


# Publish the two event cases confirmed by HL.
with closing(database()) as conn, conn:
    if conn.execute("INSERT OR IGNORE INTO imports VALUES ('eventos-itagui-sura-and-231')").rowcount:
        event_cases = json.loads(Path("casos.json").read_text(encoding="utf-8"))
        position, = conn.execute("SELECT COALESCE(MAX(position), 0) FROM catalog WHERE section='experiencias'").fetchone()
        existing = {
            title.casefold() for title, in conn.execute("""
                SELECT json_extract(content, '$.title') FROM catalog WHERE section='experiencias'
            """)
        }
        services = {
            title: key for key, title in conn.execute("""
                SELECT id, json_extract(content, '$.title') FROM catalog WHERE section='portafolio'
            """)
        }
        for event_case in event_cases:
            if event_case["title"].casefold() in existing:
                continue
            position += 1
            related = event_case.pop("related_titles")
            event_case.update(experience_kind="realizado", showcase=True, video="", quote="", client="",
                              related_cards=[services[title] for title in related if title in services])
            conn.execute("INSERT INTO catalog (id, section, position, revision, content) VALUES (?, 'experiencias', ?, 0, ?)",
                         (next_catalog_id(conn), position, json.dumps(event_case, ensure_ascii=False)))


def content_files(values, keys):
    names = set()
    for key in keys:
        value = values.get(key)
        candidates = value if isinstance(value, list) else [value]
        for url in candidates:
            if isinstance(url, str) and url.startswith("/archivos/"):
                name = urlsplit(url).path.removeprefix("/archivos/")
                if name and name == Path(name).name and name not in (".", ".."):
                    names.add(name)
    return names


page_media_fields = [key for key, spec in schema.items() if spec["kind"] in ("media", "link")]
card_media_fields = ("photos", "video", "button_url")


@app.get("/admin/historial")
def publication_history():
    if not session.get("admin"):
        return redirect(url_for("editor"))
    scope = request.args.get("tipo")
    if scope not in ("page", "card"):
        scope = None
    section = request.args.get("seccion")
    cursor = request.args.get("antes", type=int)
    if cursor is not None and not 0 < cursor <= 2 ** 53 - 1:
        abort(400)
    with closing(database()) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT history.*, CASE history.scope WHEN 'page' THEN page.revision
                                ELSE COALESCE(catalog.revision, -1) END AS live_revision
            FROM publication_history AS history CROSS JOIN page
            LEFT JOIN catalog ON history.scope = 'card' AND catalog.id = history.target
                AND catalog.section = history.section
            WHERE page.id = 1 AND (? IS NULL OR history.scope = ?)
                AND (? IS NULL OR history.section = ?)
                AND (? IS NULL OR history.id < ?)
            ORDER BY history.id DESC LIMIT 51
        """, (scope, scope, section, section, cursor, cursor)).fetchall()
    versions = []
    for row in rows[:50]:
        snapshot = json.loads(row["snapshot"])
        preview = ({schema[key]["label"]: value for key, value in snapshot.items() if key in schema}
                   if row["scope"] == "page" else
                   {"Título": snapshot["content"]["title"], "Descripción": snapshot["content"].get("description", ""),
                    "Posición": snapshot["position"]})
        versions.append(dict(row, preview=preview))
    return render_template("publication-history.html", versions=versions, csrf=csrf(),
                           sections=sections, selected_type=scope, selected_section=section,
                           next_page=rows[49]["id"] if len(rows) > 50 else None)


@app.post("/admin/historial/<int:version_id>/restaurar")
def restore_publication(version_id):
    if not session.get("admin"):
        abort(401)
    verify_csrf()
    expected = request.form.get("revision", type=int)
    if version_id > 2 ** 53 - 1:
        abort(404)
    with closing(database()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        item = conn.execute(
            "SELECT scope, section, target, snapshot FROM publication_history WHERE id = ?",
            (version_id,),
        ).fetchone()
        if item is None:
            abort(404)
        scope, section, key, raw = item
        snapshot = json.loads(raw)
        if scope == "page":
            revision, values = current()
            if expected != revision:
                abort(409, "La página cambió. Vuelve al historial antes de restaurar.")
            if any(not (files / name).is_file() for name in content_files(snapshot, page_media_fields)):
                abort(409, "Falta un archivo de esta versión. Revisa el respaldo antes de restaurar.")
            archive_page(conn, section, revision, values)
            values.update({field: value for field, value in snapshot.items()
                           if field in schema and schema[field]["group"] == section})
            conn.execute("UPDATE page SET content=?, revision=revision+1 WHERE id=1",
                         (json.dumps(values, ensure_ascii=False),))
        else:
            row = conn.execute("SELECT revision, position, content FROM catalog WHERE id=? AND section=?",
                               (key, section)).fetchone()
            if expected != (row[0] if row else -1):
                abort(409, "La ficha cambió. Vuelve al historial antes de restaurar.")
            if row is None and conn.execute("SELECT 1 FROM catalog WHERE id=?", (key,)).fetchone():
                abort(409, "Ese identificador ya pertenece a otra ficha.")
            content = snapshot["content"]
            if any(not (files / name).is_file() for name in content_files(content, card_media_fields)):
                abort(409, "Falta un archivo de esta versión. Revisa el respaldo antes de restaurar.")
            if row:
                archive_card(conn, section, key, row)
            highest, = conn.execute("""
                SELECT COALESCE(MAX(revision), -1) FROM publication_history
                WHERE scope='card' AND target=? AND section=?
            """, (key, section)).fetchone()
            conn.execute("""
                INSERT INTO catalog (id, section, position, revision, content) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET position=excluded.position,
                    revision=excluded.revision, content=excluded.content
            """, (key, section, snapshot["position"], highest + 1, json.dumps(content, ensure_ascii=False)))
    return redirect(url_for("publication_history", tipo=scope, seccion=section, restaurado=1), code=303)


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
                referenced.update(content_files(json.loads(raw), page_media_fields if is_page else card_media_fields))
            history = target.execute("SELECT scope, snapshot FROM publication_history")
            for scope, raw in history:
                version = json.loads(raw)
                names = (content_files(version, page_media_fields) if scope == "page"
                         else content_files(version["content"], card_media_fields))
                referenced.update(name for name in names if (files / name).is_file())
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


def read_photo_frames(record, urls, uploads):
    raw = request.form.get("photo_frames")
    existing = (record or {}).get("photo_frames", {})
    if not raw:
        return {url: existing[url] for url in urls if url in existing}, []

    try:
        payload = json.loads(raw)
        saved = payload["saved"]
        pending = payload["uploads"]
        if not isinstance(saved, dict) or not isinstance(pending, list) or len(pending) != len(uploads):
            raise ValueError

        def frame(settings):
            if (not isinstance(settings, dict) or settings.get("fit") not in ("contain", "cover")
                    or any(type(settings.get(axis)) is not int or not 0 <= settings[axis] <= 100
                           for axis in ("x", "y"))):
                raise ValueError
            return {key: settings[key] for key in ("fit", "x", "y")}

        saved = {url: frame(saved[url]) for url in urls if url in saved}
        pending = [frame(item) if item is not None else None for item in pending]
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Revisa el encuadre y vuelve a seleccionar las fotos nuevas.") from error
    return saved, pending


def catalog_editor(section):
    if section not in sections:
        abort(404)
    rows = catalog_rows(section)
    key = request.args.get("ficha", "")
    record = next((item for item in rows if str(item["id"]) == key), None)
    if key and key != "nueva" and record is None:
        abort(404)
    entry = record or dict(title="", description="", photos=[], video="", quote="", client="", position=max((item["position"] for item in rows), default=0)+1, revision=0)
    related_options = linked_catalog_cards() if key and section == "experiencias" else []
    def form(error=None, status=200):
        return render_template("catalog-editor.html", rows=rows, entry=entry, key=key, section=section,
                               sections=sections, csrf=csrf(), error=error, event_types=event_types,
                               concept_uses=concept_uses, related_options=related_options), status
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
            conn.execute("BEGIN IMMEDIATE")
            if record:
                prior = conn.execute("""
                    SELECT revision, position, content FROM catalog
                    WHERE id=? AND section=? AND revision=?
                """, (record["id"], section, previous)).fetchone()
                if prior is None:
                    abort(409, "Otra sesión modificó la ficha. Recarga el editor.")
                archive_card(conn, section, record["id"], prior)
            if request.form.get("accion") == "eliminar" and record:
                result = conn.execute("DELETE FROM catalog WHERE id=? AND section=? AND revision=?", (record["id"], section, previous))
            else:
                entry = {name: request.form.get(name, "").strip() for name in ("title","description","video","quote","client","button_text","button_url","category")}
                if section == "conceptos":
                    if "use_fields" in request.form:
                        selected_uses = set(request.form.getlist("uses"))
                        entry["uses"] = [key for key in concept_uses if key in selected_uses]
                    elif record:
                        entry["uses"] = record["uses"]
                    for field in ("includes", "ideal_for", "customization"):
                        entry[field] = request.form.get(field, (record or {}).get(field, "")).strip()
                        if len(entry[field]) > 2000:
                            raise ValueError("Los detalles del concepto admiten hasta 2000 caracteres por campo.")
                if section == "experiencias":
                    entry["client_request"] = request.form.get("client_request", (record or {}).get("client_request", "")).strip()
                    if len(entry["client_request"]) > 2000:
                        raise ValueError("La solicitud del cliente admite hasta 2000 caracteres.")
                    if "case_fields" in request.form:
                        kind = request.form.get("event_type", "")
                        experience_kind = request.form.get("experience_kind", (record or {}).get("experience_kind", "realizado"))
                        if experience_kind not in ("realizado", "propuesta"):
                            raise ValueError("Selecciona un tipo de publicación válido.")
                        selected = set(request.form.getlist("related_cards", type=int))
                        entry.update(event_type=kind, experience_kind=experience_kind,
                                     showcase=experience_kind == "realizado" and request.form.get("showcase") == "yes",
                                     related_cards=[item["id"] for item in related_options if item["id"] in selected])
                        if kind and kind not in event_types:
                            raise ValueError("Selecciona un tipo de evento válido.")
                    elif record:
                        entry.update({field: record[field] for field in ("event_type", "experience_kind", "showcase", "related_cards")
                                      if field in record})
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
                photo_uploads = [upload for upload in request.files.getlist("photos_file") if upload.filename]
                entry["photo_frames"], pending_frames = read_photo_frames(record, entry["photos"], photo_uploads)
                photo_frames = iter(pending_frames)
                if entry["video"]:
                    validate_url(entry["video"], "media")
                if entry["button_url"]:
                    validate_url(entry["button_url"], "link")
                for field in ("photos_file","video_file"):
                    uploads = photo_uploads if field == "photos_file" else request.files.getlist(field)
                    for upload in uploads:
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
                            url = "/archivos/" + filename
                            entry["photos"].append(url)
                            frame = next(photo_frames, None)
                            if frame:
                                entry["photo_frames"][url] = frame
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
                    result = conn.execute("INSERT INTO catalog (id,section,position,revision,content) VALUES (?,?,?,0,?)",
                                          (next_catalog_id(conn), section, entry["position"], raw))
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
