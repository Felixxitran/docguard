"""Tâche d'analyse : texte extrait -> LLM -> sortie validée -> citations vérifiées -> base."""
import json
import logging
import re
from uuid import UUID

from sqlalchemy import text

from .. import audit
from ..config import settings
from ..db import tenant_session
from dataclasses import dataclass

from . import guard
from .budget import DbMeter, cost_micros
from .client import LLMResult, Meter, ResilientLLM, get_llm
from .errors import BudgetExceeded, InvalidOutput
from .prompts import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt
from .schemas import DocumentAnalysis

log = logging.getLogger("docguard.analysis")

_CLAIM = text("""
    UPDATE documents SET analysis_status = 'running', analysis_error = NULL
     WHERE id = :id AND status IN ('extracted', 'reviewed') AND analysis_status IN ('queued', 'running')
 RETURNING id
""")


def _norm(s: str) -> str:
    """Compare sans tenir compte des espaces, des retours à la ligne, des majuscules et des guillemets typographiques."""
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip().casefold()


def verify_quotes(result: DocumentAnalysis, pages: list[tuple[int, str]]) -> dict:
    """Anti-hallucination : une citation n'est "vérifiée" que si elle existe VRAIMENT dans le document.
    Si la page indiquée est fausse mais la citation existe ailleurs, on corrige la page."""
    by_page = {n: _norm(t) for n, t in pages}
    flags, unverified = [], 0
    for f in result.risk_flags:
        q = _norm(f.quote)
        page = f.page if f.page in by_page and q and q in by_page[f.page] else None
        if page is None and q:
            page = next((n for n, t in by_page.items() if q in t), None)
        ok = page is not None
        unverified += 0 if ok else 1
        flags.append({**f.model_dump(), "page": page if ok else f.page, "quote_verified": ok})
    return {**result.model_dump(), "risk_flags": flags, "unverified_quotes": unverified}


@dataclass
class Outcome:
    result: dict
    security_flags: list[dict]
    needs_review: bool
    llm: LLMResult


def run_model_analysis(pages: list[tuple[int, str]], truncated: bool, llm: ResilientLLM, meter: Meter) -> Outcome:
    """Tout ce qui se passe entre "texte extrait" et "résultat prêt à stocker". Les évaluations (evals/)
    appellent CETTE fonction : on teste le vrai code de production, pas une copie."""
    findings = guard.scan_document(pages)  # 1) détection d'injection côté entrée
    out = llm.run(system=SYSTEM_PROMPT, user=build_user_prompt(pages, truncated, guard.new_nonce()),
                  schema_model=DocumentAnalysis, tool_name="record_analysis", meter=meter)
    result = verify_quotes(out.parsed, pages)  # 2) citations vérifiées
    findings += guard.scan_output(result, "\n".join(t for _, t in pages))  # 3) contrôle de la sortie
    flags = [f.as_dict() for f in findings]
    needs_review = truncated or result["unverified_quotes"] > 0 or bool(flags)
    return Outcome(result, flags, needs_review, out)


def _set_status(tenant_id: UUID, document_id: UUID, status: str, error: str | None, action: str | None = None):
    with tenant_session(tenant_id) as db:
        db.execute(text("UPDATE documents SET analysis_status=:s, analysis_error=:e WHERE id=:id"),
                   {"s": status, "e": error, "id": document_id})
        if action:
            audit.record(db, tenant_id=tenant_id, user_id=None, action=action,
                         resource_type="document", resource_id=document_id)


def fail_analysis(tenant_id: UUID, document_id: UUID, code: str) -> None:
    _set_status(tenant_id, document_id, "failed", code, "document.analysis_failed")


def process_analysis(tenant_id: UUID, document_id: UUID, llm: ResilientLLM | None = None) -> str:
    """Renvoie 'done' | 'failed' | 'budget_exceeded' | 'skipped'. Une exception = erreur TEMPORAIRE (réessai)."""
    with tenant_session(tenant_id) as db:
        if db.execute(_CLAIM, {"id": document_id}).first() is None:
            log.info("skip analysis document=%s", document_id)
            return "skipped"
        rows = db.execute(text("SELECT page_number, text FROM document_pages WHERE document_id=:d "
                               "ORDER BY page_number"), {"d": document_id}).all()

    pages, total, truncated = [], 0, False
    for n, t in rows:
        if total + len(t) > settings.llm_max_input_chars and pages:
            truncated = True  # on coupe à une frontière de page
            break
        pages.append((n, t))
        total += len(t)
    if not pages:
        fail_analysis(tenant_id, document_id, "no_text")
        return "failed"

    llm = llm or get_llm()
    try:
        outcome = run_model_analysis(pages, truncated, llm, DbMeter(tenant_id, document_id))
    except BudgetExceeded:
        _set_status(tenant_id, document_id, "budget_exceeded", "budget_exceeded", "llm.budget_exceeded")
        return "budget_exceeded"
    except InvalidOutput:
        fail_analysis(tenant_id, document_id, "invalid_output")
        return "failed"
    # LLMUnavailable n'est pas attrapée : le worker réessaiera avec backoff

    out, result = outcome.llm, outcome.result
    cost = cost_micros(out.model, out.input_tokens, out.output_tokens)
    with tenant_session(tenant_id) as db:
        db.execute(text(
            "INSERT INTO document_analyses (tenant_id, document_id, result, provider, model, prompt_version, "
            "input_tokens, output_tokens, cost_micros, truncated, needs_human_review, security_flags) "
            "VALUES (:t, :d, CAST(:r AS jsonb), :p, :m, :v, :i, :o, :c, :tr, :nr, CAST(:sf AS jsonb))"),
            {"t": tenant_id, "d": document_id, "r": json.dumps(result), "p": out.provider,
             "m": out.model, "v": PROMPT_VERSION, "i": out.input_tokens, "o": out.output_tokens, "c": cost,
             "tr": truncated, "nr": outcome.needs_review, "sf": json.dumps(outcome.security_flags)})
        db.execute(text("UPDATE documents SET analysis_status='done', analysis_error=NULL WHERE id=:id"),
                   {"id": document_id})
        audit.record(db, tenant_id=tenant_id, user_id=None, action="document.analyzed",
                     resource_type="document", resource_id=document_id)
        if outcome.security_flags:
            audit.record(db, tenant_id=tenant_id, user_id=None, action="document.security_flags",
                         resource_type="document", resource_id=document_id)
    log.info("analysed document=%s model=%s cost_micros=%d", document_id, out.model, cost)
    return "done"
