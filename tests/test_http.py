import json
from pathlib import Path

import main


def test_index_has_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
    assert "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"


def test_index_has_version_for_cache_busting(client):
    version = json.loads(Path("static/version.json").read_text())["version"]
    body = client.get("/").text
    assert "__APP_VERSION__" not in body
    assert f"/static/app.js?v={version}" in body
    assert f"/static/style.css?v={version}" in body


def test_index_has_no_inline_scripts():
    html = Path("static/index.html").read_text()
    js = Path("static/app.js").read_text()
    assert "<script>" not in html
    assert "onclick=" not in html and "onclick=" not in js


def test_static_files_have_security_headers(client):
    r = client.get("/static/style.css")
    assert r.status_code == 200
    assert r.headers["x-content-type-options"] == "nosniff"


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_api_docs_disabled(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_path_traversal_in_static_is_blocked(client):
    r = client.get("/static/../main.py")
    assert r.status_code == 404
    r = client.get("/static/%2e%2e/main.py")
    assert r.status_code == 404


def test_version_loader_survives_broken_file(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    assert main.load_version() == ""
    (tmp_path / "version.json").write_text("{nonsense")
    assert main.load_version() == ""


def test_head_requests_for_monitoring(client):
    assert client.head("/").status_code == 200
    assert client.head("/health").status_code == 200


def test_no_native_dialogs_in_frontend():
    """Konvence: žádné alert()/confirm()/prompt() — blokují stránku i WebSocket, jen vlastní modal."""
    import re
    code = "\n".join(
        line for line in Path("static/app.js").read_text().splitlines()
        if not line.lstrip().startswith(("//", "*", "/*"))
    )
    assert not re.search(r"(?<![\w.])(alert|confirm|prompt)\s*\(", code)
    assert 'id="confirm-overlay"' in Path("static/index.html").read_text()
