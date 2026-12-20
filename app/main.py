import logging
import uuid

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .config import settings
from .db import engine
from .routers import analysis, auth, documents, review

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("docguard")

prod = settings.env == "production"
app = FastAPI(
    title="DocGuard API", version="0.1.0",
    docs_url=None if prod else "/docs", redoc_url=None, openapi_url=None if prod else "/openapi.json",
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("x-request-id") or str(uuid.uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    if request.url.path.startswith("/ui"):
        # L'écran de revue affiche du texte venant de documents non fiables : aucun script externe ni inline,
        # aucune connexion hors du site, impossible d'être mis en iframe.
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        response.headers["Referrer-Policy"] = "no-referrer"
    log.info("%s %s -> %s rid=%s", request.method, request.url.path, response.status_code, rid)
    return response


@app.get("/healthz", include_in_schema=False)
def healthz():  # le processus est vivant
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def readyz():  # prêt à recevoir du trafic (base de données joignable)
    with engine.connect() as c:
        c.execute(text("SELECT 1"))
    return {"status": "ready"}


app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(analysis.router)
app.include_router(review.router)
app.mount("/ui", StaticFiles(directory=Path(__file__).parent / "static" / "review", html=True), name="ui")
