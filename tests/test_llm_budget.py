"""Plafond de dépense : atomique, isolé par client, journal en ajout seulement."""
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import tenant_session
from app.llm.budget import DbMeter, cost_micros, month_summary
from app.llm.errors import BudgetExceeded

MODEL = "claude-sonnet-5-5"  # 3 $ / 15 $ par million de tokens => réserver (1000 in, 100 out) = 4 500 micro-$


def tid(client, headers):
    import uuid
    return uuid.UUID(client.get("/me", headers=headers).json()["tenant_id"])


def set_limit(client, headers, usd):
    assert client.put("/budget", headers=headers, json={"monthly_limit_usd": usd}).status_code == 200


def test_cost_formula():
    assert cost_micros(MODEL, 1000, 100) == 4500
    assert cost_micros("unknown-model", 1000, 100) == 22500  # tarif prudent pour un modèle inconnu


def test_reservation_blocks_at_the_limit(client, tenant_a):
    h, _ = tenant_a
    set_limit(client, h, 0.0100)  # 10 000 micro-$ : deux réservations passent, la 3e non
    m = DbMeter(tid(client, h), None)
    m.reserve(f"anthropic:{MODEL}", MODEL, 1000, 100)
    m.reserve(f"anthropic:{MODEL}", MODEL, 1000, 100)
    with pytest.raises(BudgetExceeded):
        m.reserve(f"anthropic:{MODEL}", MODEL, 1000, 100)
    assert client.get("/budget", headers=h).json()["spent_usd"] == pytest.approx(0.009)


def test_settle_replaces_estimate_by_actual_cost_and_logs(client, tenant_a):
    h, _ = tenant_a
    m = DbMeter(tid(client, h), None)
    res = m.reserve(f"anthropic:{MODEL}", MODEL, 1000, 100)
    m.settle(res, usage=(100, 10), status="ok", error_code=None, latency_ms=12)   # coût réel : 450
    res = m.reserve(f"anthropic:{MODEL}", MODEL, 1000, 100)
    m.settle(res, usage=None, status="error", error_code="http_503", latency_ms=5)  # erreur : rien n'est facturé
    s = client.get("/budget", headers=h).json()
    assert s["spent_usd"] == pytest.approx(0.00045) and s["calls"] == 2
    with tenant_session(tid(client, h)) as db:
        rows = db.execute(text("SELECT status, cost_micros FROM llm_usage ORDER BY id")).all()
    assert rows == [("ok", 450), ("error", 0)]


def test_concurrent_requests_cannot_overspend(client, tenant_a):
    h, _ = tenant_a
    set_limit(client, h, 0.045)  # exactement 10 réservations de 4 500
    t = tid(client, h)
    results = []
    def worker():
        try:
            DbMeter(t, None).reserve(f"anthropic:{MODEL}", MODEL, 1000, 100)
            results.append("ok")
        except BudgetExceeded:
            results.append("blocked")
    threads = [threading.Thread(target=worker) for _ in range(25)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert results.count("ok") == 10 and results.count("blocked") == 15
    assert month_summary(t)["spent_usd"] == pytest.approx(0.045)


def test_budgets_are_isolated_between_tenants(client, tenant_a, tenant_b):
    ha, _ = tenant_a
    hb, _ = tenant_b
    DbMeter(tid(client, ha), None).reserve(f"anthropic:{MODEL}", MODEL, 1000, 100)
    assert client.get("/budget", headers=ha).json()["spent_usd"] > 0
    assert client.get("/budget", headers=hb).json()["spent_usd"] == 0
    with tenant_session(tid(client, hb)) as db:  # SQL brut côté B : aucune ligne de A
        for table in ("tenant_spend", "llm_usage", "tenant_budgets", "document_analyses"):
            assert db.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0


def test_usage_ledger_is_append_only(client, tenant_a):
    h, _ = tenant_a
    m = DbMeter(tid(client, h), None)
    m.settle(m.reserve(f"anthropic:{MODEL}", MODEL, 10, 10), usage=(1, 1), status="ok", error_code=None, latency_ms=1)
    for sql in ("UPDATE llm_usage SET cost_micros = 0", "DELETE FROM llm_usage"):
        with pytest.raises(DBAPIError):
            with tenant_session(tid(client, h)) as db:
                db.execute(text(sql))


def test_only_admin_can_change_budget(client, tenant_a):
    from tests.test_worker import viewer_headers
    h, _ = tenant_a
    v = viewer_headers(client, h)
    assert client.put("/budget", headers=v, json={"monthly_limit_usd": 999}).status_code == 403
    assert client.get("/budget", headers=v).status_code == 403
    assert client.put("/budget", headers=h, json={"monthly_limit_usd": -1}).status_code == 422
