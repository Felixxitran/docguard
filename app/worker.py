"""Worker d'extraction : lit la file SQS, extrait le texte, enregistre le résultat.

Lancer :  python -m app.worker

Garanties :
- Idempotent : un message livré deux fois ne produit pas de doublon (SQS livre "au moins une fois").
- Isolation : tout accès base passe par tenant_session -> la RLS s'applique comme dans l'API.
- Pas de transaction ouverte pendant le téléchargement ni l'extraction.
- Échec définitif (PDF corrompu...) : marqué `failed` tout de suite. Échec temporaire :
  nouvel essai avec backoff, puis `failed` après WORKER_MAX_ATTEMPTS.
"""
import hashlib
import json
import logging
import signal
import time
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, text

from . import audit
from .config import settings
from .db import tenant_session
from .extraction import PermanentError, extract_pages
from .jobs import JobQueue, Message, get_queue
from .llm import analysis
from .models import DocumentPage
from .storage import Storage, StorageError, check_key, get_storage

log = logging.getLogger("docguard.worker")

_CLAIM = text("""
    UPDATE documents
       SET status = 'processing', attempts = attempts + 1, error = NULL
     WHERE id = :id AND status IN ('uploaded', 'queued', 'processing')
 RETURNING storage_key, sha256
""")


@dataclass
class Result:
    outcome: str  # extracted | failed | skipped


def _fail(tenant_id: UUID, document_id: UUID, code: str) -> None:
    with tenant_session(tenant_id) as db:
        db.execute(text("UPDATE documents SET status='failed', error=:e WHERE id=:id"),
                   {"e": code, "id": document_id})
        audit.record(db, tenant_id=tenant_id, user_id=None, action="document.extraction_failed",
                     resource_type="document", resource_id=document_id)


def process_document(tenant_id: UUID, document_id: UUID, storage: Storage | None = None) -> Result:
    """Traite UN document. Lève une exception si l'erreur est temporaire (=> nouvel essai)."""
    storage = storage or get_storage()

    # 1) Réserver le document (transaction courte)
    with tenant_session(tenant_id) as db:
        row = db.execute(_CLAIM, {"id": document_id}).first()
    if row is None:
        # Inexistant (ou autre client : la RLS le cache) ou déjà traité => rien à faire
        log.info("skip document=%s (not found or already processed)", document_id)
        return Result("skipped")

    # 2) Télécharger + vérifier l'intégrité (hors transaction)
    try:
        if not row.storage_key.startswith(f"{tenant_id}/"):
            raise PermanentError("storage_key_mismatch")  # un client ne lit jamais le dossier d'un autre
        check_key(row.storage_key)
        data = storage.get_bytes(row.storage_key, settings.max_upload_bytes)
        if hashlib.sha256(data).hexdigest() != row.sha256:
            raise PermanentError("integrity_check_failed")
        pages = extract_pages(data, max_pages=settings.max_pdf_pages,
                              max_chars=settings.max_extracted_chars)
    except PermanentError as e:
        _fail(tenant_id, document_id, e.code)
        return Result("failed")
    except StorageError:
        _fail(tenant_id, document_id, "invalid_storage_object")
        return Result("failed")

    # 3) Enregistrer le résultat (une seule transaction : tout ou rien)
    auto = settings.auto_analyze and settings.llm_enabled and get_queue().enabled
    with tenant_session(tenant_id) as db:
        db.execute(delete(DocumentPage).where(DocumentPage.document_id == document_id))
        db.add_all([DocumentPage(tenant_id=tenant_id, document_id=document_id, page_number=i,
                                 text=t, char_count=len(t)) for i, t in enumerate(pages, start=1)])
        db.execute(text("UPDATE documents SET status='extracted', page_count=:n, error=NULL, "
                        "extracted_at=now(), analysis_status = CASE WHEN :auto THEN 'queued' ELSE analysis_status END "
                        "WHERE id=:id"),
                   {"n": len(pages), "id": document_id, "auto": auto})
        audit.record(db, tenant_id=tenant_id, user_id=None, action="document.extracted",
                     resource_type="document", resource_id=document_id)
    log.info("extracted document=%s pages=%d", document_id, len(pages))
    if auto:  # APRÈS le commit : le message d'analyse ne précède jamais les données
        try:
            get_queue().enqueue_analysis(tenant_id, document_id)
        except Exception:
            log.exception("could not enqueue analysis document=%s (use POST /analyze)", document_id)
    return Result("extracted")


def _run_extract(tenant_id: UUID, document_id: UUID, storage: Storage | None) -> None:
    process_document(tenant_id, document_id, storage)


def _run_analyze(tenant_id: UUID, document_id: UUID, storage: Storage | None) -> None:
    analysis.process_analysis(tenant_id, document_id)


# type de message -> (traitement, quoi faire si les essais sont épuisés)
_HANDLERS = {
    "extract": (_run_extract, lambda t, d: _fail(t, d, "processing_error")),
    "analyze": (_run_analyze, lambda t, d: analysis.fail_analysis(t, d, "llm_unavailable")),
}


def handle_message(msg: Message, queue: JobQueue, storage: Storage | None = None) -> None:
    try:
        payload = json.loads(msg.body)
        tenant_id, document_id = UUID(payload["tenant_id"]), UUID(payload["document_id"])
        run, give_up = _HANDLERS[payload.get("type", "extract")]
    except (ValueError, KeyError, TypeError):
        log.error("poison message dropped")  # message illisible : inutile de le réessayer
        queue.delete(msg)
        return

    try:
        run(tenant_id, document_id, storage)
    except Exception:
        log.exception("transient failure document=%s attempt=%d", document_id, msg.receive_count)
        if msg.receive_count >= settings.worker_max_attempts:
            try:
                give_up(tenant_id, document_id)
                queue.delete(msg)
            except Exception:
                log.exception("could not mark failure; leaving message for the DLQ")
            return
        # Backoff exponentiel : 30 s, 60 s, 120 s... (max 15 min)
        queue.retry_later(msg, min(30 * 2 ** (msg.receive_count - 1), 900))
        return
    queue.delete(msg)


def run_once(queue: JobQueue | None = None, storage: Storage | None = None,
             wait_seconds: int = 0) -> int:
    """Traite les messages actuellement disponibles. Renvoie leur nombre (utile aux tests)."""
    queue = queue or get_queue()
    msgs = queue.receive(max_messages=10, wait_seconds=wait_seconds)
    for m in msgs:
        handle_message(m, queue, storage)
    return len(msgs)


def run_forever() -> None:
    queue, storage = get_queue(), get_storage()
    if not queue.enabled:
        raise SystemExit("QUEUE_BACKEND=sqs is required to run the worker")
    stop = False

    def _stop(*_):
        nonlocal stop
        stop = True  # arrêt propre : on finit le message en cours (ECS envoie SIGTERM)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("worker started (region=%s)", settings.aws_region)
    while not stop:
        try:
            run_once(queue, storage, wait_seconds=settings.worker_wait_seconds)
        except Exception:
            log.exception("polling error")
            time.sleep(5)
    log.info("worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_forever()
