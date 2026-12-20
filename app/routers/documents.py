import hashlib
import logging
import os
import tempfile
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import audit
from ..config import settings
from ..db import tenant_session
from ..deps import Principal, get_db, get_principal, require_roles
from ..jobs import get_queue
from ..models import Document, DocumentPage
from ..schemas import DocumentOut, DocumentTextOut, DownloadUrlOut, PageOut
from ..storage import get_storage

log = logging.getLogger("docguard.documents")
router = APIRouter(prefix="/documents", tags=["documents"])
CHUNK = 1024 * 1024


def _safe_name(name: str | None) -> str:
    """Garde seulement le nom de base (bloque ../../etc/passwd) et limite la taille."""
    base = os.path.basename((name or "document.pdf").replace("\\", "/"))
    return (base or "document.pdf")[:200]


def _read_and_validate(file: UploadFile):
    """Lit le fichier par morceaux dans un fichier temporaire (mémoire puis disque si gros),
    en calculant le SHA-256 et en vérifiant type + taille AVANT d'écrire quoi que ce soit
    dans le stockage définitif. Renvoie (fichier_temporaire, taille, sha256)."""
    spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    sha, size, first = hashlib.sha256(), 0, True
    try:
        while chunk := file.file.read(CHUNK):
            if first:
                if not chunk.startswith(b"%PDF-"):  # on vérifie le contenu, pas l'extension
                    raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Only PDF files are accepted")
                first = False
            size += len(chunk)
            if size > settings.max_upload_bytes:
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                    f"File larger than {settings.max_upload_mb} MB")
            sha.update(chunk)
            spool.write(chunk)
        if size == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Empty file")
    except BaseException:
        spool.close()
        raise
    return spool, size, sha.hexdigest()


def _enqueue(p: Principal, doc_id: UUID) -> bool:
    """Envoie le travail à la file. Appelé APRÈS le commit : le worker trouve toujours la ligne."""
    queue = get_queue()
    if not queue.enabled:
        return False
    try:
        queue.enqueue_extraction(p.tenant_id, doc_id)
        return True
    except Exception:
        log.exception("enqueue failed document=%s", doc_id)
        with tenant_session(p.tenant_id) as db:  # on revient à 'uploaded' : POST /reprocess pourra relancer
            db.execute(text("UPDATE documents SET status='uploaded' WHERE id=:id AND status='queued'"),
                       {"id": doc_id})
        return False


@router.post("", response_model=DocumentOut, status_code=201)
def upload_document(file: UploadFile, p: Principal = Depends(require_roles("admin", "reviewer"))):
    # Ordre voulu : 1) valider  2) stocker  3) enregistrer en base (commit)  4) mettre en file.
    # (La session est ouverte ici et non via get_db, pour que le commit ait lieu AVANT l'envoi en file.)
    storage = get_storage()
    spool, size, sha = _read_and_validate(file)
    storage_key = f"{p.tenant_id}/{uuid4()}.pdf"
    queue_on = get_queue().enabled
    try:
        storage.put(storage_key, spool)
    finally:
        spool.close()

    try:
        with tenant_session(p.tenant_id) as db:
            doc = Document(tenant_id=p.tenant_id, uploaded_by=p.user_id, filename=_safe_name(file.filename),
                           content_type="application/pdf", size_bytes=size, sha256=sha,
                           storage_key=storage_key, status="queued" if queue_on else "uploaded")
            db.add(doc)
            db.flush()
            audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="document.upload",
                         resource_type="document", resource_id=doc.id)
            db.refresh(doc)
            out = DocumentOut.model_validate(doc)
    except BaseException:
        try:
            storage.delete(storage_key)  # pas d'objets orphelins si la base refuse
        except Exception:
            log.exception("orphan object left in storage: %s", storage_key)
        raise

    if queue_on and not _enqueue(p, out.id):
        out.status = "uploaded"
    return out


@router.get("", response_model=list[DocumentOut])
def list_documents(limit: int = 50, offset: int = 0,
                   _: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 200))
    # Aucun filtre tenant ici volontairement : c'est la RLS de PostgreSQL qui l'applique.
    stmt = select(Document).order_by(Document.created_at.desc()).limit(limit).offset(max(0, offset))
    return db.scalars(stmt).all()


@router.get("/{doc_id}", response_model=DocumentOut)
def get_document(doc_id: UUID, _: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:  # document d'un autre client => même réponse que "inexistant"
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


@router.get("/{doc_id}/text", response_model=DocumentTextOut)
def get_document_text(doc_id: UUID, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    if doc.status not in ("extracted", "reviewed"):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Text not available (status: {doc.status})")
    pages = db.scalars(select(DocumentPage).where(DocumentPage.document_id == doc_id)
                       .order_by(DocumentPage.page_number)).all()
    audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="document.text_read",
                 resource_type="document", resource_id=doc_id)  # les lectures aussi sont tracées
    return DocumentTextOut(document_id=doc_id, page_count=len(pages),
                           pages=[PageOut.model_validate(x) for x in pages])


@router.get("/{doc_id}/download-url", response_model=DownloadUrlOut)
def get_download_url(doc_id: UUID, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """URL signée à courte durée de vie : le fichier ne transite pas par l'API."""
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    ttl = settings.presigned_url_ttl_seconds
    url = get_storage().presigned_get_url(doc.storage_key, doc.filename, ttl)
    if url is None:
        raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "Signed URLs require STORAGE_BACKEND=s3")
    audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="document.download_url",
                 resource_type="document", resource_id=doc_id)
    return DownloadUrlOut(url=url, expires_in=ttl)


@router.post("/{doc_id}/reprocess", response_model=DocumentOut, status_code=202)
def reprocess_document(doc_id: UUID, p: Principal = Depends(require_roles("admin", "reviewer"))):
    """Relance l'extraction d'un document en échec (ou resté en attente)."""
    if not get_queue().enabled:
        raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "Queue is not configured")
    with tenant_session(p.tenant_id) as db:
        row = db.execute(
            text("UPDATE documents SET status='queued', error=NULL "
                 "WHERE id=:id AND status IN ('uploaded','queued','failed') RETURNING id"),
            {"id": doc_id}).first()
        if row is None:
            doc = db.get(Document, doc_id)
            if doc is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
            raise HTTPException(status.HTTP_409_CONFLICT, f"Cannot reprocess a document in status {doc.status}")
        audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="document.reprocess",
                     resource_type="document", resource_id=doc_id)
    if not _enqueue(p, doc_id):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Could not enqueue the job, retry later")
    with tenant_session(p.tenant_id) as db:
        return DocumentOut.model_validate(db.get(Document, doc_id))
