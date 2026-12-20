"""L'écran de revue : fichiers servis avec une politique de sécurité stricte, sans script ni style inline."""
import re
from pathlib import Path

UI = Path(__file__).parent.parent / "app" / "static" / "review"


def test_ui_is_served_with_strict_csp(client):
    r = client.get("/ui/")
    assert r.status_code == 200 and "DocGuard" in r.text
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer"
    assert client.get("/ui/review.js").status_code == 200 and client.get("/ui/review.css").status_code == 200
    assert "content-security-policy" not in client.get("/healthz").headers  # ne casse pas /docs et l'API


def test_html_has_no_inline_script_or_style():
    html = (UI / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) and " style=" not in html and not re.search(r"\son\w+=", html)


def test_js_never_writes_document_text_as_html():
    js = (UI / "review.js").read_text()
    assert "innerHTML" not in js and "outerHTML" not in js and "insertAdjacentHTML" not in js and "document.write" not in js
    assert "eval(" not in js and "localStorage" not in js and "sessionStorage" not in js  # le jeton reste en mémoire
