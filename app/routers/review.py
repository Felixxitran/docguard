"""Revue humaine : un humain accepte, corrige ou rejette le résultat de l'IA. Chaque décision est conservée."""
import json
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import audit
from ..db import tenant_session
from ..deps import Principal, get_db, get_principal, require_roles
from ..llm.analysis import verify_quotes
from ..models import Document
from ..schemas import ReviewIn, ReviewOut, ReviewQueueItem

log = logging.getLogger("docguard.review")
router = APIRouter(tags=["review"])

_LATEST = ("SELECT id, result, needs_human_review, security_flags FROM document_analyses "
           "WHERE document_id = :d ORDER BY created_at DESC, id LIMIT 1")


@router.get("/review-queue", response_model=list[ReviewQueueItem])
def review_queue(limit: int = 50, _: Principal = Depends(require_roles("admin", "reviewer")),
                 db: Session = Depends(get_db)):
    """Documents analysés mais pas encore validés. Les cas à risque (alertes, citations non vérifiées) d'abord."""
    rows = db.execute(text("""
        SELECT d.id AS document_id, d.filename, a.id AS analysis_id, d.created_at, a.needs_human_review,
               COALESCE((a.result->>'unverified_quotes')::int, 0) AS unverified_quotes,
               jsonb_array_length(a.security_flags) AS security_flag_count,
               (SELECT count(*) FROM jsonb_array_elements(a.result->'risk_flags') f
                 WHERE f->>'severity' = 'high')::int AS high_risk_count
          FROM documents d
          JOIN LATERAL (SELECT * FROM document_analyses x WHERE x.document_id = d.id
                         ORDER BY x.created_at DESC, x.id LIMIT 1) a ON true
         WHERE d.analysis_status = 'done' AND d.status = 'extracted'
         ORDER BY a.needs_human_review DESC, (jsonb_array_length(a.security_flags) > 0) DESC, d.created_at ASC
         LIMIT :lim"""), {"lim": max(1, min(limit, 200))}).mappings().all()
    return [dict(r) for r in rows]


@router.post("/documents/{doc_id}/review", response_model=ReviewOut, status_code=201)
def submit_review(doc_id: UUID, body: ReviewIn, p: Principal = Depends(require_roles("admin", "reviewer")),
                  db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    latest = db.execute(text(_LATEST), {"d": doc_id}).mappings().first()
    if latest is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No analysis to review")
    if latest["id"] != body.analysis_id:  # quelqu'un a relancé l'analyse : l'humain n'a pas vu ce résultat
        raise HTTPException(status.HTTP_409_CONFLICT, "A newer analysis exists; reload before reviewing")
    already = db.execute(text("SELECT 1 FROM analysis_reviews WHERE analysis_id = :a AND decision <> 'rejected'"),
                         {"a": body.analysis_id}).first()
    if already:
        raise HTTPException(status.HTTP_409_CONFLICT, "This analysis has already been reviewed")

    comment = (body.comment or "").strip() or None
    if body.decision == "corrected" and body.corrected_result is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "corrected_result is required")
    if body.decision != "corrected" and body.corrected_result is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "corrected_result only allowed when corrected")
    if body.decision == "rejected" and not comment:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A comment is required to reject")
    if body.decision == "approved" and latest["needs_human_review"] and not body.acknowledge_warnings:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This analysis has warnings (unverified quotes or security alerts); "
                            "acknowledge them to approve, or correct/reject it")

    final = None
    if body.decision == "approved":
        final = latest["result"]
    elif body.decision == "corrected":
        pages = [(r[0], r[1]) for r in db.execute(
            text("SELECT page_number, text FROM document_pages WHERE document_id = :d ORDER BY page_number"),
            {"d": doc_id})]
        final = verify_quotes(body.corrected_result, pages)  # on recalcule : le champ quote_verified n'est jamais cru

    row = db.execute(text(
        "INSERT INTO analysis_reviews (tenant_id, document_id, analysis_id, reviewer_id, decision, final_result, comment) "
        "VALUES (:t, :d, :a, :u, :dec, CAST(:fr AS jsonb), :c) RETURNING id, document_id, analysis_id, reviewer_id, "
        "decision, final_result, comment, created_at"),
        {"t": p.tenant_id, "d": doc_id, "a": body.analysis_id, "u": p.user_id, "dec": body.decision,
         "fr": json.dumps(final) if final is not None else None, "c": comment}).mappings().one()
    if body.decision != "rejected":
        doc.status = "reviewed"
    audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action=f"document.review_{body.decision}",
                 resource_type="document", resource_id=doc_id)
    return dict(row)


@router.get("/documents/{doc_id}/review", response_model=ReviewOut)
def get_review(doc_id: UUID, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if db.get(Document, doc_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    row = db.execute(text(
        "SELECT id, document_id, analysis_id, reviewer_id, decision, final_result, comment, created_at "
        "FROM analysis_reviews WHERE document_id = :d ORDER BY created_at DESC, id LIMIT 1"),
        {"d": doc_id}).mappings().first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No review yet")
    audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="document.review_read",
                 resource_type="document", resource_id=doc_id)
    return dict(row)
