"""Exercise catalog import, navigation and publication in an isolated build database."""
import json
import os
import re
import secrets
import sqlite3
import zipfile
import tempfile
from pathlib import Path
from io import BytesIO
from urllib.parse import urlencode
from unittest.mock import patch

with tempfile.TemporaryDirectory() as directory:
    os.environ["HL_DATA_DIR"] = directory
    os.environ["HL_ADMIN_PASSWORD"] = secrets.token_hex(24)
    os.environ.pop("RAILWAY_ENVIRONMENT_ID", None)
    with sqlite3.connect(Path(directory) / "contenido.sqlite") as legacy:
        legacy.execute("""
            CREATE TABLE lead_followup (
                lead_id INTEGER PRIMARY KEY, status TEXT NOT NULL
                    CHECK (status IN ('nueva', 'contactada', 'cerrada')),
                note TEXT NOT NULL DEFAULT '', contacted_on TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 0
            )
        """)
        legacy.execute("INSERT INTO lead_followup VALUES (999, 'cerrada', 'Seguimiento histórico', '2026-01-01', 3)")
    from app import app, catalog_rows, seed_editorial
    from lead_mail import send_notice
    with sqlite3.connect(Path(directory) / "contenido.sqlite") as migrated:
        assert migrated.execute("""
            SELECT status, note, contacted_on, revision, next_on FROM lead_followup WHERE lead_id=999
        """).fetchone() == ("cerrada", "Seguimiento histórico", "2026-01-01", 3, "")


    client = app.test_client()
    for route in ("/", "/conceptos", "/portafolio", "/experiencias", "/contacto", "/eventos-empresariales", "/admin"):
        page = client.get(route)
        assert b'class="brand-link" href="/"' in page.data, route
        assert b'>Inicio</a>' not in page.data, route
        assert page.status_code == 200, route
        assert b'class="site-header"' in page.data and b'class="site-footer"' in page.data, route
    home = client.get("/").data
    assert all(link in home for link in (b"/contacto#solicitud", b"/portafolio", b"/conceptos", b"/eventos-empresariales"))
    home_main = home.split(b"<main>", 1)[1].split(b"</main>", 1)[0]
    assert home_main.count(b'href="/conceptos"') == 1
    assert b"Shows y vestuarios para eventos en" in home_main
    assert all(label in home for label in (b">Portafolio</a>", b">Conceptos</a>", b">Experiencias</a>", b">Contacto</a>"))
    business = client.get("/eventos-empresariales").get_data(as_text=True)
    assert all(title in business for title in ("Lanzamientos", "Activaciones de marca", "Celebraciones de empresa"))
    portfolio = client.get("/portafolio").get_data(as_text=True)
    assert "Música en vivo" in portfolio
    assert '<a class="card-quote" href="/contacto#solicitud">Cotizar mi evento</a>' in portfolio
    assert "AGENDA TU EXPERIENCIA" not in portfolio
    contact_page = client.get("/contacto").get_data(as_text=True)
    assert contact_page.count("Hablemos de tu evento.") == 1
    assert contact_page.count('href="https://wa.me/573024646764"') == 1
    assert contact_page.count('href="https://www.instagram.com/hlproducciones.co/"') == 1
    assert "Comparte los datos básicos" not in contact_page
    assert "Fecha estimada (opcional)" in contact_page
    assert b"/contacto?tipo=empresarial#solicitud" in client.get("/eventos-empresariales").data
    assert b'<option value="empresarial" selected>' in client.get("/contacto?tipo=empresarial").data
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200 and sitemap.data.count(b"<loc>") == 57
    assert b"/conceptos?ficha=" in sitemap.data and b"/experiencias?ficha=" in sitemap.data
    assert b"/portafolio?ficha=" in sitemap.data and b"/contacto?ficha=" not in sitemap.data
    assert b"/portafolio?ficha=48</loc>" not in sitemap.data
    assert b"Sitemap:" in client.get("/robots.txt").data
    visitor = app.test_client()
    assert visitor.get("/admin/solicitudes/respaldo").status_code == 401
    assert visitor.get("/admin/solicitudes/nuevas").status_code == 401
    assert visitor.get("/admin/solicitudes").status_code == 302
    origin_card = catalog_rows("conceptos")[1]
    card_id = origin_card["id"]
    campaign = urlencode({"utm_source": "instagram", "utm_medium": "paid_social",
                          "utm_campaign": "Eventos de empresa", "utm_content": "Anuncio nocturno"})
    share = visitor.get(f"/conceptos?ficha={card_id}&{campaign}")
    assert share.status_code == 200
    assert f'data-catalog-card="{card_id}"' in share.get_data(as_text=True)
    assert "Qué incluye" in share.get_data(as_text=True)
    assert f"/contacto?ficha={card_id}#solicitud" in share.get_data(as_text=True)
    assert f'/conceptos?ficha={card_id}' in share.get_data(as_text=True)
    assert b'property="og:image"' in share.data
    assert visitor.get(f"/portafolio?ficha={card_id}").status_code == 404
    for event in ("view", "quote"):
        assert visitor.post("/catalogo/actividad", data={"ficha": card_id, "evento": event},
                            headers={"Sec-Fetch-Site": "same-origin"}).status_code == 204
    assert visitor.post("/catalogo/actividad", data={"ficha": card_id, "evento": "view"},
                        headers={"Sec-Fetch-Site": "cross-site"}).status_code == 204
    assert visitor.get("/admin/metricas").status_code == 302
    assert visitor.get("/admin/historial").status_code == 302
    for reference in (str(card_id), str(card_id), "", "99999999"):
        assert visitor.post("/catalogo/actividad", data={"ficha": reference, "evento": "whatsapp"},
                            headers={"Sec-Fetch-Site": "same-origin"}).status_code == 204
    with sqlite3.connect(Path(directory) / "contenido.sqlite") as clicks:
        assert clicks.execute("""
            SELECT card_id, utm_campaign, clicks FROM whatsapp_clicks ORDER BY card_id
        """).fetchall() == [(0, "Eventos de empresa", 1), (card_id, "Eventos de empresa", 2)]
        assert clicks.execute("SELECT count(*) FROM leads").fetchone()[0] == 0
    contact = visitor.get(f"/contacto?ficha={card_id}").get_data(as_text=True)
    assert f'name="ficha" value="{card_id}"' in contact
    submission = re.search(r'name="submission" value="([a-f0-9]+)"', contact)[1]
    with visitor.session_transaction() as public_session:
        public_csrf = public_session["csrf"]
    lead = dict(submission=submission, name="Consulta de prueba", email="contacto@example.com",
                channel="email", event_type="empresarial", city="Medellín", permission="yes", ficha=str(card_id))
    assert visitor.post("/contacto/solicitud", data=lead).status_code == 403
    lead["csrf"] = public_csrf
    assert visitor.post("/contacto/solicitud", data=dict(lead, email="inválido")).status_code == 400
    assert visitor.post("/contacto/solicitud", data=dict(lead, channel="whatsapp")).status_code == 400
    assert visitor.post("/contacto/solicitud", data=dict(lead, event_type="")).status_code == 400
    mail_variables = {
        "HL_RESEND_API_KEY": "test-key", "HL_LEAD_MAIL_FROM": "sender@example.com",
        "HL_LEAD_MAIL_TO": "recipient@example.com",
    }
    os.environ.update(mail_variables)
    confirmation = visitor.post("/contacto/solicitud", data=lead, follow_redirects=True)
    assert "Recibimos tu solicitud" in confirmation.get_data(as_text=True)
    assert visitor.post("/contacto/solicitud", data=lead).status_code == 303
    with patch("lead_mail.urlopen") as send:
        send_notice(("test-key", "sender@example.com", "recipient@example.com"), submission,
                    "https://example.com/admin/solicitudes", 1)
        outbound = send.call_args.args[0]
        assert b"/admin/solicitudes?solicitud=1" in outbound.data
        assert b"contacto@example.com" not in outbound.data
    with sqlite3.connect(Path(directory) / "contenido.sqlite") as queued:
        assert queued.execute("""
            SELECT channel, city, event_type, message, utm_source, utm_medium, utm_campaign, utm_content FROM leads
        """).fetchone() == ("email", "Medellín", "empresarial", "", "instagram", "paid_social",
                            "Eventos de empresa", "Anuncio nocturno")
        assert queued.execute("SELECT submission FROM lead_mail").fetchall() == [(submission,)]
        assert queued.execute("SELECT card_id FROM lead_source").fetchall() == [(card_id,)]
        assert queued.execute("SELECT views, clicks, submissions FROM card_metrics").fetchall() == [(1, 1, 1)]
    for key in mail_variables:
        os.environ.pop(key)
    for section, count in (("conceptos",38),("portafolio",6)):
        rows = catalog_rows(section)
        assert len(rows) == count
        for row in rows:
            assert row["title"] and row["photos"], row
            assert all(Path("public" + url).is_file() for url in row["photos"])
    concept_details = ("includes", "ideal_for", "customization")
    concepts = catalog_rows("conceptos")
    assert sum(not concept["description"] for concept in concepts) == 37
    assert "personajes de catrina" in next(concept["description"] for concept in concepts if concept["title"] == "Mexicano")
    for concept in concepts:
        detail = visitor.get(f"/conceptos?ficha={concept['id']}")
        markup = detail.get_data(as_text=True)
        assert detail.status_code == 200
        assert all(concept[field] in markup for field in concept_details), concept["title"]
        assert "Conecta tu evento con la fuerza de la naturaleza" not in markup
        assert "Elegancia absoluta, presencia escénica" not in markup
        if not concept["description"]:
            assert f'<meta name="description" content="{concept["includes"][:160]}">' in markup

    experience_records = catalog_rows("experiencias")
    proposals = [row for row in experience_records if row["experience_kind"] == "propuesta"]
    cases = [row for row in experience_records if row["experience_kind"] == "realizado"]
    assert len(proposals) == 6
    assert {row["title"] for row in cases} == {"Fiestas de Itagüí", "Fiesta de SURA en The Brown"}
    seed_editorial()
    assert catalog_rows("experiencias") == experience_records
    experiences = visitor.get("/experiencias").get_data(as_text=True)
    portfolio = visitor.get("/portafolio").get_data(as_text=True)
    assert 'id="proposals-heading"' in experiences and 'id="experience-cases-heading"' in experiences
    corporate = visitor.get("/eventos-empresariales").get_data(as_text=True)
    assert "Fiesta de SURA en The Brown" in corporate and "Fiestas de Itagüí" not in corporate
    contextual_quote = app.test_client()
    for case in cases:
        assert case["title"] in experiences and case["title"] not in portfolio
        for photo in case["photos"]:
            assert visitor.get(photo).status_code == 200
            thumbnail = photo.removesuffix(".webp") + ".variant-320.webp"
            assert visitor.get(thumbnail).status_code == 200
            assert Path("public" + thumbnail).stat().st_size < Path("public" + photo).stat().st_size
        assert case["photos"][0].removesuffix(".webp") + ".variant-320.webp" in experiences
        if case["event_type"] == "empresarial":
            contact_url = f"/contacto?ficha={case['id']}"
            assert b'<option value="empresarial" selected>' in contextual_quote.get(contact_url).data
            assert b'<option value="social" selected>' in contextual_quote.get(contact_url + "&tipo=social").data
        detail = visitor.get(f"/experiencias?ficha={case['id']}").get_data(as_text=True)
        assert case["description"] in detail and "Servicios y conceptos relacionados" in detail
    for proposal in proposals:
        assert proposal["title"] in experiences and proposal["title"] not in portfolio
        assert visitor.get(proposal["photos"][0]).status_code == 200
        detail = visitor.get(f"/experiencias?ficha={proposal['id']}").get_data(as_text=True)
        assert "<p>Propuesta temática</p>" in detail and proposal["related_cards"]
        assert all(f'/conceptos?ficha={key}' in detail for key in proposal["related_cards"])

    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert client.post("/admin", data={"csrf":csrf,"clave":os.environ["HL_ADMIN_PASSWORD"]}).status_code == 303
    assert client.get("/admin?modulo=experiencias&ficha=nueva").status_code == 200
    proposal = proposals[0]
    panel_url = f"/admin?modulo=experiencias&ficha={proposal['id']}"
    panel = client.get(panel_url).get_data(as_text=True)
    assert '<option value="propuesta" selected>' in panel
    assert b'<option value="empresarial" selected>' in contextual_quote.get(f"/contacto?ficha={proposal['id']}").data
    with client.session_transaction() as session:
        proposal_csrf = session["csrf"]
    edit = client.post(panel_url, data={
        "csrf": proposal_csrf, "revision": proposal["revision"], "title": proposal["title"],
        "position": proposal["position"], "description": "Propuesta editada en el panel",
        "photos": proposal["photos"][0], "case_fields": "1", "experience_kind": "propuesta",
        "event_type": proposal["event_type"], "related_cards": proposal["related_cards"], "showcase": "yes",
    })
    assert edit.status_code == 303
    assert "Propuesta editada en el panel" in client.get("/experiencias").get_data(as_text=True)
    assert proposal["title"] not in client.get("/portafolio").get_data(as_text=True)
    photo_card = catalog_rows("conceptos")[0]
    edit_photos = f"/admin?modulo=conceptos&ficha={photo_card['id']}"
    saved_url = photo_card["photos"][0]
    def photo_form(**overrides):
        payload = {
            "csrf": proposal_csrf, "revision": photo_card["revision"], "title": photo_card["title"],
            "position": photo_card["position"], "photos": saved_url,
            "photo_frames": json.dumps({
                "saved": {saved_url: {"fit": "contain", "x": 20, "y": 30}},
                "uploads": [{"fit": "cover", "x": 5, "y": 10}],
            }),
            "photos_file": (BytesIO(Path("public/media/escena.webp").read_bytes()), "artista.webp"),
        }
        return payload | overrides

    assert client.post(edit_photos, data=photo_form(photo_frames='{"saved": {}, "uploads": [{"fit": "cover", "x": 101, "y": 10}]}')).status_code == 400
    assert client.post(edit_photos, data=photo_form()).status_code == 303
    framed = catalog_rows("conceptos")[0]
    new_url = framed["photos"][1]
    assert framed["photo_frames"][new_url] == {"fit": "cover", "x": 5, "y": 10}
    assert framed["photo_frames"][saved_url] == {"fit": "contain", "x": 20, "y": 30}
    assert client.post(edit_photos, data={
        "csrf": proposal_csrf, "revision": framed["revision"], "title": framed["title"],
        "position": framed["position"], "photos": new_url + "\n" + saved_url,
        "use_fields": "1", "uses": ["pista", "invalido"],
    }).status_code == 303
    assert catalog_rows("conceptos")[0]["uses"] == ["pista"]
    assert '--photo-x: 5%; --photo-y: 10%' in visitor.get("/conceptos").get_data(as_text=True)
    assert '--photo-x: 20%; --photo-y: 30%' in visitor.get(f"/conceptos?ficha={framed['id']}").get_data(as_text=True)

    assert client.get("/admin/solicitudes/nuevas").json["count"] == 1
    backup = client.get("/admin/solicitudes/respaldo")
    backup_path = Path(directory) / "test-backup.sqlite"
    with zipfile.ZipFile(BytesIO(backup.data)) as bundle:
        assert bundle.testzip() is None
        backup_path.write_bytes(bundle.read("contenido.sqlite"))
    backup.close()
    with sqlite3.connect(backup_path) as snapshot:
        assert snapshot.execute("SELECT count(*) FROM leads").fetchone()[0] == 1
        assert snapshot.execute("SELECT count(*) FROM request_limits").fetchone()[0] == 0
    inbox = client.get("/admin/solicitudes")
    assert client.get("/admin/solicitudes/nuevas").json["count"] == 0
    assert inbox.get_data(as_text=True).count("Consulta de prueba") == 1
    assert inbox.headers["Cache-Control"] == "no-store"
    assert f'/conceptos?ficha={card_id}' in inbox.get_data(as_text=True)
    assert client.get("/admin/metricas").status_code == 200
    assert b"contacto@example.com" not in client.get("/admin/metricas").data
    metrics = client.get("/admin/metricas").get_data(as_text=True)
    assert "Anuncio nocturno" in metrics
    whatsapp_section = metrics.split("<h2>Clics directos a WhatsApp</h2>", 1)[1]
    assert origin_card["title"] in whatsapp_section and "Enlace general" in whatsapp_section
    assert "Eventos de empresa" in whatsapp_section and "<td>2</td>" in whatsapp_section
    with client.session_transaction() as admin:
        lead_csrf = admin["csrf"]
    assert client.post("/admin/solicitudes/1/estado", data={"status": "contactada"}).status_code == 403
    assert client.post("/admin/solicitudes/1/estado", data={"csrf": lead_csrf, "status": "contactada", "revision": 0,
                     "note": "Confirmó por teléfono", "contacted_on": "2026-12-01", "next_on": "2026-12-02"}).status_code == 303
    assert client.post("/admin/solicitudes/1/estado",
                       data={"csrf": lead_csrf, "status": "cerrada", "revision": 0}).status_code == 409
    assert "Confirmó por teléfono" in client.get("/admin/solicitudes?orden=antiguas").get_data(as_text=True)
    assert b"Consulta de prueba" in client.get("/admin/solicitudes?estado=contactada").data
    assert b"Consulta de prueba" not in client.get("/admin/solicitudes?estado=nueva").data
    assert b"Consulta de prueba" in client.get("/admin/solicitudes?seguimiento=pendiente").data
    for revision, status in ((1, "cotizada"), (2, "ganada")):
        assert client.post("/admin/solicitudes/1/estado", data={"csrf": lead_csrf, "status": status,
                                                              "revision": revision}).status_code == 303
    assert b"Consulta de prueba" not in client.get("/admin/solicitudes?seguimiento=pendiente").data
    assert b"<td>1</td><td>1</td><td>1</td>" in client.get("/admin/metricas").data
    assert b"srcset=" in client.get("/conceptos").data
    for path in ("/conceptos", "/portafolio"):
        assert b'class="preview-grid"' in client.get(path).data
    category = origin_card["category"]
    filtered = client.get("/conceptos?" + urlencode({"categoria": category})).get_data(as_text=True)
    assert filtered.count('class="preview-card"') == sum(row["category"] == category for row in catalog_rows("conceptos"))
    assert f"<p>{category}</p>" not in filtered
    matches = client.get("/conceptos?q=neon&uso=pista").get_data(as_text=True)
    assert matches.count('class="preview-card"') == 1 and "Neón Party" in matches
    assert "No encontramos conceptos" in client.get("/conceptos?q=neon&uso=recepcion").get_data(as_text=True)
    assert b'<link rel="canonical" href=' in client.get("/conceptos?q=neon").data
    for route in ("/", "/conceptos", "/portafolio", "/experiencias", "/contacto"):
        page = client.get(route)
        assert b"data-live-edit" in page.data and b"<dialog" in page.data, route
        assert page.headers["Cache-Control"] == "no-store"
    inline_url = "/admin?en_pagina=1&grupo=Portada"
    page = client.get(inline_url)
    assert page.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert b'name="f17"' in page.data and b'name="f52"' not in page.data
    with client.session_transaction() as admin:
        edit_csrf = admin["csrf"]
    assert client.post(inline_url, data={"revision": 0, "f17": "Titular de prueba"}).status_code == 403
    saved = client.post(inline_url, data={"csrf": edit_csrf, "revision": 0, "f17": "Titular de prueba"}, follow_redirects=True)
    assert b"data-edit-saved" in saved.data
    assert "Titular de prueba" in client.get("/").get_data(as_text=True)
    assert client.post(inline_url, data={"csrf": edit_csrf, "revision": 0, "f17": "Versión anterior"}).status_code == 409
    assert b"data-live-edit" not in app.test_client().get("/").data
    history = client.get("/admin/historial?tipo=page")
    restore_path = re.search(r'action="(/admin/historial/\d+/restaurar)"', history.get_data(as_text=True))[1]
    assert client.post(restore_path, data={"csrf": edit_csrf, "revision": 0}).status_code == 409
    assert client.post(restore_path, data={"csrf": edit_csrf, "revision": 1}).status_code == 303
    assert "Titular de prueba" not in client.get("/").get_data(as_text=True)
    with client.session_transaction() as session:
        csrf = session["csrf"]
    url = "/admin?modulo=experiencias&ficha=nueva&en_pagina=1"
    block = b"\x00\x00\x00\x18ftypisom" + bytes(4 * 1024 * 1024 - 12)
    total = len(block) * 33
    token = "a" * 32 + "-" + str(total)
    chunk_url = "/admin?accion=subir-video&carga=" + token + "&offset="
    assert client.post(chunk_url+"0", data=block).status_code == 403
    for offset in range(0,total,len(block)):
        result = client.post(chunk_url+str(offset), data=block, headers={"X-CSRF-Token":csrf})
        assert result.json["offset"] == offset + len(block)
        if offset == 0:
            assert client.post(chunk_url+"0", data=block, headers={"X-CSRF-Token":csrf}).json["offset"] == len(block)
    response = client.post(url, data=dict(csrf=csrf, carga=token, position="1", title="Evento de prueba", description="HL presentó una apertura coreográfica.", client_request="El cliente pidió una apertura.", case_fields="1", event_type="empresarial", showcase="yes", related_cards=str(card_id), photo_alt="Artista durante el evento", quote="Testimonio de prueba", client="Cliente de prueba", photos_file=(BytesIO(Path("public/media/escena.webp").read_bytes()),"evento.webp")))
    assert response.status_code == 303
    experiences = client.get("/experiencias").get_data(as_text=True)
    assert "Testimonio de prueba" in experiences and 'id="experience-cases-heading"' in experiences
    row = next(row for row in catalog_rows("experiencias") if row["title"] == "Evento de prueba")
    assert 'alt="Artista durante el evento"' in experiences
    assert "Evento de prueba" not in client.get("/portafolio").get_data(as_text=True)
    assert "Evento de prueba" in client.get("/eventos-empresariales").get_data(as_text=True)
    case_detail = client.get(f"/experiencias?ficha={row['id']}").get_data(as_text=True)
    assert "Servicios y conceptos relacionados" in case_detail
    assert "Qué pidió el cliente" in case_detail and "El cliente pidió una apertura." in case_detail
    assert "Qué produjo HL" in case_detail and "HL presentó una apertura coreográfica." in case_detail
    assert f"/conceptos?ficha={card_id}" in case_detail
    video = client.get(row["video"], headers={"Range":"bytes=0-11"})
    assert video.status_code == 206 and video.data == block[:12]
    assert video.headers["Content-Range"].endswith("/" + str(total))
    restored = Path(directory) / "restore"
    response = client.get("/admin/solicitudes/respaldo")
    with zipfile.ZipFile(BytesIO(response.data)) as bundle:
        bundle.extractall(restored)
    response.close()
    with sqlite3.connect(restored / "contenido.sqlite") as snapshot:
        assert snapshot.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert snapshot.execute("SELECT count(*) FROM leads").fetchone()[0] == 1
        assert snapshot.execute("SELECT count(*) FROM catalog WHERE section='experiencias'").fetchone()[0] == len(experience_records) + 1
    assert (restored / row["video"].lstrip("/")).stat().st_size == total
    assert (restored / row["photos"][0].lstrip("/")).read_bytes() == Path("public/media/escena.webp").read_bytes()
    url = f"/admin?modulo=experiencias&ficha={row['id']}"
    assert client.get(url).status_code == 200
    assert client.post(url, data=dict(csrf=csrf, revision=row["revision"], accion="eliminar")).status_code == 303
    assert all(item["id"] != row["id"] for item in catalog_rows("experiencias"))
    history = client.get("/admin/historial?tipo=card")
    restore_path = re.search(r'action="(/admin/historial/\d+/restaurar)"', history.get_data(as_text=True))[1]
    assert client.post(restore_path, data={"csrf": csrf, "revision": -1}).status_code == 303
    recovered = next(item for item in catalog_rows("experiencias") if item["id"] == row["id"])
    assert recovered["id"] == row["id"] and recovered["video"] == row["video"]
    assert recovered["revision"] > row["revision"]
    limited = app.test_client()
    limited.get("/admin")
    with limited.session_transaction() as failed_session:
        failed_csrf = failed_session["csrf"]
    login_data = {"csrf": failed_csrf, "clave": "clave incorrecta"}
    for _ in range(5):
        assert limited.post("/admin", data=login_data, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 401
    locked = limited.post("/admin", data=login_data, environ_overrides={"REMOTE_ADDR": "192.0.2.1"})
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) > 0
    for _ in range(8):
        assert visitor.post("/contacto/solicitud", data=lead, environ_overrides={"REMOTE_ADDR": "192.0.2.2"}).status_code == 303
    assert visitor.post("/contacto/solicitud", data=lead, environ_overrides={"REMOTE_ADDR": "192.0.2.2"}).status_code == 429
    whatsapp = dict(lead, submission=secrets.token_hex(16), phone="+57 300 123 4567",
                    channel="whatsapp", email="", ficha="")
    assert visitor.post("/contacto/solicitud", data=whatsapp,
                        environ_overrides={"REMOTE_ADDR": "192.0.2.3"}).status_code == 303
    assert b"https://wa.me/573001234567" in client.get("/admin/solicitudes").data

    notified = app.test_client()
    detail_path = "/admin/solicitudes?solicitud=1"
    login_page = notified.get(detail_path, follow_redirects=True)
    assert login_page.request.path == "/admin" and b"Consulta de prueba" not in login_page.data
    assert login_page.request.args["solicitud"] == "1"
    with notified.session_transaction() as access:
        login_csrf = access["csrf"]
    detail = notified.post("/admin?solicitud=1",
                           data={"csrf": login_csrf, "clave": os.environ["HL_ADMIN_PASSWORD"]},
                           follow_redirects=True)
    assert detail.request.path == "/admin/solicitudes" and detail.request.args["solicitud"] == "1"
    assert b"<details open>" in detail.data and b"Consulta de prueba" in detail.data
    assert b"https://wa.me/573001234567" not in detail.data
    assert notified.get("/admin/solicitudes?solicitud=999").status_code == 404
    with notified.session_transaction() as admin:
        detail_csrf = admin["csrf"]
    updated = notified.post("/admin/solicitudes/1/estado",
                            data={"csrf": detail_csrf, "status": "ganada", "view": "solicitud"})
    assert updated.status_code == 303 and updated.location == detail_path
    print("Verificados portada, catálogo, fichas, casos, campañas, cotizaciones, avisos, migración y respaldo.")
