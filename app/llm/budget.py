"""Plafond de dépense mensuel par client, appliqué par la base de données.

Principe "réserver puis régler" :
1. AVANT l'appel, on réserve le coût maximal possible avec UN SEUL UPDATE conditionnel
   (`spent + estimation <= plafond`). L'UPDATE est atomique : 20 requêtes simultanées ne
   peuvent pas dépasser le plafond, contrairement à "lire le total puis décider".
2. APRÈS l'appel, on remplace l'estimation par le coût réel et on journalise l'appel.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from uuid import UUID

from sqlalchemy import text

from ..config import settings
from ..db import tenant_session
from .errors import BudgetExceeded


def price_per_mtok(model: str) -> tuple[float, float]:
    """(entrée, sortie) en dollars par million de tokens. Modèle inconnu => tarif élevé (prudent)."""
    p = settings.model_prices.get(model)
    return (p[0], p[1]) if p else (15.0, 75.0)


def cost_micros(model: str, input_tokens: int, output_tokens: int) -> int:
    pin, pout = price_per_mtok(model)
    # 1 $ / million de tokens = 1 micro-dollar par token
    return round(input_tokens * pin + output_tokens * pout)


def current_month() -> date:
    return datetime.now(timezone.utc).date().replace(day=1)


def tenant_limit_micros(db, tenant_id: UUID) -> int:
    row = db.execute(text("SELECT monthly_limit_micros FROM tenant_budgets WHERE tenant_id = :t"),
                     {"t": tenant_id}).first()
    return row[0] if row else round(settings.default_monthly_budget_usd * 1_000_000)


@dataclass
class Reservation:
    provider_key: str
    model: str
    estimate_micros: int


class DbMeter:
    def __init__(self, tenant_id: UUID, document_id: UUID | None):
        self.tenant_id, self.document_id = tenant_id, document_id

    def reserve(self, provider_key: str, model: str, est_input_tokens: int, max_output_tokens: int) -> Reservation:
        est = cost_micros(model, est_input_tokens, max_output_tokens)  # pire cas
        month = current_month()
        with tenant_session(self.tenant_id) as db:
            limit = tenant_limit_micros(db, self.tenant_id)
            db.execute(text("INSERT INTO tenant_spend (tenant_id, month) VALUES (:t, :m) ON CONFLICT DO NOTHING"),
                       {"t": self.tenant_id, "m": month})
            row = db.execute(
                text("UPDATE tenant_spend SET spent_micros = spent_micros + :est "
                     "WHERE tenant_id = :t AND month = :m AND spent_micros + :est <= :limit "
                     "RETURNING spent_micros"),
                {"est": est, "t": self.tenant_id, "m": month, "limit": limit}).first()
        if row is None:
            raise BudgetExceeded(f"monthly budget of {limit / 1e6:.2f} USD would be exceeded")
        return Reservation(provider_key, model, est)

    def settle(self, res: Reservation, *, usage: tuple[int, int] | None, status: str,
               error_code: str | None, latency_ms: int) -> None:
        in_tok, out_tok = usage or (0, 0)
        actual = cost_micros(res.model, in_tok, out_tok) if usage else 0  # appel en erreur = non facturé
        provider, _, model = res.provider_key.partition(":")
        with tenant_session(self.tenant_id) as db:
            db.execute(text("UPDATE tenant_spend SET spent_micros = GREATEST(0, spent_micros + :d) "
                            "WHERE tenant_id = :t AND month = :m"),
                       {"d": actual - res.estimate_micros, "t": self.tenant_id, "m": current_month()})
            db.execute(text(
                "INSERT INTO llm_usage (tenant_id, document_id, provider, model, status, error_code, "
                "input_tokens, output_tokens, cost_micros, latency_ms) "
                "VALUES (:t, :d, :p, :m, :s, :e, :i, :o, :c, :l)"),
                {"t": self.tenant_id, "d": self.document_id, "p": provider, "m": model, "s": status,
                 "e": error_code, "i": in_tok, "o": out_tok, "c": actual, "l": latency_ms})


def month_summary(tenant_id: UUID) -> dict:
    with tenant_session(tenant_id) as db:
        limit = tenant_limit_micros(db, tenant_id)
        spent = db.execute(text("SELECT spent_micros FROM tenant_spend WHERE tenant_id=:t AND month=:m"),
                           {"t": tenant_id, "m": current_month()}).scalar() or 0
        calls = db.execute(text("SELECT count(*) FROM llm_usage WHERE tenant_id=:t AND created_at >= :m"),
                           {"t": tenant_id, "m": current_month()}).scalar()
    return {"month": current_month().isoformat(), "limit_usd": limit / 1e6, "spent_usd": spent / 1e6,
            "remaining_usd": max(0, limit - spent) / 1e6, "calls": calls}
