"""Exercise catalog import, navigation and publication in an isolated build database."""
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
    from app import app, catalog_rows, publish_catalog_editorial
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
    assert b"/contacto?tipo=empresarial#solicitud" in client.get("/eventos-empresariales").data
    assert b'<option value="empresarial" selected>' in client.get("/contacto?tipo=empresarial").data
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200 and sitemap.data.count(b"<loc>") == 6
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
    concepts = {row["id"]: row for row in catalog_rows("conceptos")}
    assert all(row.get(field) for row in concepts.values() for field in ("includes", "ideal_for", "customization"))
    proposals = catalog_rows("experiencias")
    assert len(proposals) == 8 and all(row["publication_kind"] == "proposal" for row in proposals)
    for proposal in proposals:
        source_id, = proposal["related_cards"]
        assert proposal["photos"] and set(proposal["photos"]) <= set(concepts[source_id]["photos"])
        detail = client.get(f"/experiencias?ficha={proposal['id']}").get_data(as_text=True)
        assert "Propuesta temática" in detail and f"/conceptos?ficha={source_id}" in detail
    portfolio = client.get("/portafolio").get_data(as_text=True)
    assert 'aria-labelledby="proposals-heading"' in portfolio and 'aria-labelledby="cases-heading"' not in portfolio
    assert all(proposal["title"] in portfolio for proposal in proposals)
    business = client.get("/eventos-empresariales").get_data(as_text=True)
    assert "Recepción Golden Luxe" in business and "Jardín de Hadas" not in business

    with sqlite3.connect(Path(directory) / "contenido.sqlite") as original, sqlite3.connect(":memory:") as existing:
        original.backup(existing)
        existing.execute("DELETE FROM imports WHERE name='editorial-tematicas-2026'")
        existing.execute("DELETE FROM catalog WHERE section='experiencias'")
        existing.execute("""
            UPDATE catalog SET content=json_remove(json_set(content, '$.includes', 'Texto del equipo'), '$.ideal_for')
            WHERE id=?
        """, (card_id,))
        publish_catalog_editorial(existing)
        values = existing.execute("SELECT json_extract(content,'$.includes'), json_extract(content,'$.ideal_for') FROM catalog WHERE id=?",
                                  (card_id,)).fetchone()
        assert values == ("Texto del equipo", concepts[card_id]["ideal_for"])
        initial_proposals = existing.execute("SELECT id FROM catalog WHERE section='experiencias'").fetchall()
        assert len(initial_proposals) == len(proposals)
        existing.execute("DELETE FROM catalog WHERE id=?", (initial_proposals[0][0],))
        publish_catalog_editorial(existing)
        assert existing.execute("SELECT COUNT(*) FROM catalog WHERE section='experiencias'").fetchone()[0] == len(proposals) - 1

    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert client.post("/admin", data={"csrf":csrf,"clave":os.environ["HL_ADMIN_PASSWORD"]}).status_code == 303
    chosen = proposals[0]
    edit_proposal = f"/admin?modulo=experiencias&ficha={chosen['id']}"
    proposal_form = client.get(edit_proposal).get_data(as_text=True)
    assert '<option value="proposal" selected>' in proposal_form
    with client.session_transaction() as session:
        proposal_csrf = session["csrf"]
    assert client.post(edit_proposal, data=dict(
        csrf=proposal_csrf, revision=chosen["revision"], position=chosen["position"], title=chosen["title"],
        description="Una propuesta ajustada desde el panel.", event_type=chosen["event_type"], case_fields="1",
        publication_kind="proposal", showcase="yes", photos="\n".join(chosen["photos"]),
        related_cards=chosen["related_cards"],
    )).status_code == 303
    assert "Una propuesta ajustada desde el panel." in client.get(f"/experiencias?ficha={chosen['id']}").get_data(as_text=True)
    assert client.get("/admin?modulo=experiencias&ficha=nueva").status_code == 200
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
    assert b"Anuncio nocturno" in client.get("/admin/metricas").data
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
    response = client.post(url, data=dict(csrf=csrf, carga=token, position="1", title="Evento de prueba", case_fields="1", event_type="empresarial", showcase="yes", related_cards=str(card_id), photo_alt="Artista durante el evento", quote="Testimonio de prueba", client="Cliente de prueba", photos_file=(BytesIO(Path("public/media/escena.webp").read_bytes()),"evento.webp")))
    assert response.status_code == 303
    experiences = client.get("/experiencias").get_data(as_text=True)
    assert "Testimonio de prueba" in experiences and 'class="experience-cards"' in experiences
    row = next(item for item in catalog_rows("experiencias") if item["title"] == "Evento de prueba")
    assert row["publication_kind"] == "event"
    assert 'alt="Artista durante el evento"' in experiences
    portfolio = client.get("/portafolio").get_data(as_text=True)
    assert "Evento de prueba" in portfolio and 'aria-labelledby="cases-heading"' in portfolio
    assert "Evento de prueba" in client.get("/eventos-empresariales").get_data(as_text=True)
    case_detail = client.get(f"/experiencias?ficha={row['id']}").get_data(as_text=True)
    assert "Servicios y conceptos relacionados" in case_detail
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
        assert snapshot.execute("SELECT count(*) FROM catalog WHERE section='experiencias'").fetchone()[0] == len(proposals) + 1
    assert (restored / row["video"].lstrip("/")).stat().st_size == total
    assert (restored / row["photos"][0].lstrip("/")).read_bytes() == Path("public/media/escena.webp").read_bytes()
    url = f"/admin?modulo=experiencias&ficha={row['id']}"
    assert client.get(url).status_code == 200
    assert client.post(url, data=dict(csrf=csrf, revision=row["revision"], accion="eliminar")).status_code == 303
    assert len(catalog_rows("experiencias")) == len(proposals)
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
