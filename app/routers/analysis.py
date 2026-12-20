import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import audit
from ..config import settings
from ..db import tenant_session
from ..deps import Principal, get_db, get_principal, require_roles
from ..jobs import get_queue
from ..llm.budget import month_summary
from ..models import Document
from ..schemas import AnalysisOut, BudgetIn, BudgetOut, DocumentOut

log = logging.getLogger("docguard.analysis_api")
router = APIRouter(tags=["analysis"])


@router.post("/documents/{doc_id}/analyze", response_model=DocumentOut, status_code=202)
def analyze_document(doc_id: UUID, p: Principal = Depends(require_roles("admin", "reviewer"))):
    """Lance (ou relance) l'analyse IA d'un document dont le texte est déjà extrait."""
    if not (settings.llm_enabled and get_queue().enabled):
        raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "LLM analysis is not configured")
    with tenant_session(p.tenant_id) as db:
        doc = db.get(Document, doc_id)
        if doc is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
        if doc.status not in ("extracted", "reviewed"):
            raise HTTPException(status.HTTP_409_CONFLICT, f"Text not extracted yet (status: {doc.status})")
        if doc.analysis_status == "running":
            raise HTTPException(status.HTTP_409_CONFLICT, "Analysis already running")
        doc.analysis_status, doc.analysis_error = "queued", None
        audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="document.analyze_requested",
                     resource_type="document", resource_id=doc_id)
        db.flush()
        db.refresh(doc)
        out = DocumentOut.model_validate(doc)
    try:
        get_queue().enqueue_analysis(p.tenant_id, doc_id)
    except Exception:
        log.exception("enqueue analysis failed document=%s", doc_id)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Could not enqueue the job, retry later")
    return out


@router.get("/documents/{doc_id}/analysis", response_model=AnalysisOut)
def get_analysis(doc_id: UUID, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    row = db.execute(text(
        "SELECT id, document_id, created_at, provider, model, prompt_version, cost_micros, truncated, "
        "needs_human_review, security_flags, result FROM document_analyses WHERE document_id = :d "
        "ORDER BY created_at DESC, id LIMIT 1"), {"d": doc_id}).mappings().first()
    if row is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"No analysis available (status: {doc.analysis_status})")
    audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="document.analysis_read",
                 resource_type="document", resource_id=doc_id)
    return AnalysisOut(**{k: v for k, v in row.items() if k != "cost_micros"}, cost_usd=row["cost_micros"] / 1e6)


@router.get("/budget", response_model=BudgetOut)
def get_budget(p: Principal = Depends(require_roles("admin", "reviewer"))):
    return month_summary(p.tenant_id)


@router.put("/budget", response_model=BudgetOut)
def set_budget(body: BudgetIn, p: Principal = Depends(require_roles("admin"))):
    with tenant_session(p.tenant_id) as db:
        db.execute(text(
            "INSERT INTO tenant_budgets (tenant_id, monthly_limit_micros) VALUES (:t, :l) "
            "ON CONFLICT (tenant_id) DO UPDATE SET monthly_limit_micros = :l, updated_at = now()"),
            {"t": p.tenant_id, "l": round(body.monthly_limit_usd * 1_000_000)})
        audit.record(db, tenant_id=p.tenant_id, user_id=p.user_id, action="budget.update",
                     resource_type="tenant", resource_id=p.tenant_id)
    return month_summary(p.tenant_id)
