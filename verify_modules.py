"""Exercise catalog import, navigation and publication in an isolated build database."""
import os
import secrets
import tempfile
from pathlib import Path
from io import BytesIO

with tempfile.TemporaryDirectory() as directory:
    os.environ["HL_DATA_DIR"] = directory
    os.environ["HL_ADMIN_PASSWORD"] = secrets.token_hex(24)
    os.environ.pop("RAILWAY_ENVIRONMENT_ID", None)
    from app import app, catalog_rows

    client = app.test_client()
    for route in ("/", "/conceptos", "/portafolio", "/experiencias", "/contacto", "/admin"):
        assert client.get(route).status_code == 200, route
    for section, count in (("conceptos",38),("portafolio",11)):
        rows = catalog_rows(section)
        assert len(rows) == count
        for row in rows:
            assert row["title"] and row["photos"], row
            assert all(Path("public" + url).is_file() for url in row["photos"])
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert client.post("/admin", data={"csrf":csrf,"clave":os.environ["HL_ADMIN_PASSWORD"]}).status_code == 303
    assert client.get("/admin?modulo=experiencias&ficha=nueva").status_code == 200
    with client.session_transaction() as session:
        csrf = session["csrf"]
    url = "/admin?modulo=experiencias&ficha=nueva"
    response = client.post(url, data=dict(csrf=csrf, position="1", title="Evento de prueba", quote="Testimonio de prueba", client="Cliente de prueba", photos_file=(BytesIO(Path("public/media/escena.webp").read_bytes()),"evento.webp")))
    assert response.status_code == 303
    assert "Testimonio de prueba" in client.get("/experiencias").get_data(as_text=True)
    row = catalog_rows("experiencias")[0]
    url = f"/admin?modulo=experiencias&ficha={row['id']}"
    assert client.get(url).status_code == 200
    assert client.post(url, data=dict(csrf=csrf, revision=row["revision"], accion="eliminar")).status_code == 303
    assert not catalog_rows("experiencias")
    print("Verificados 38 conceptos, 11 fichas de portafolio, navegación, acceso y publicación.")
