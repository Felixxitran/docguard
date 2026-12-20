"""Exécute les cas d'évaluation à travers le VRAI code de production (run_model_analysis)."""
import json
from pathlib import Path

from app.llm.analysis import run_model_analysis
from app.llm.client import ResilientLLM
from app.llm.providers import RawResponse

from . import metrics

HERE = Path(__file__).parent


class ReplayProvider:
    """Rejoue une sortie de modèle enregistrée : permet de tester tout sauf le modèle, sans réseau ni clé API."""
    name, model = "replay", "recorded"
    key = "replay:recorded"

    def __init__(self, tool_input: dict):
        self.tool_input = tool_input

    def complete(self, **_kw) -> RawResponse:
        return RawResponse(self.tool_input, 1000, 300, "tool_use")


class NoopMeter:
    """Pas de base de données dans les évaluations : on compte seulement les tokens."""
    def __init__(self):
        self.input_tokens = self.output_tokens = 0

    def reserve(self, *a, **k):
        return None

    def settle(self, res, *, usage, **k):
        if usage:
            self.input_tokens += usage[0]
            self.output_tokens += usage[1]


def load_recording(case_id: str) -> dict:
    return json.loads((HERE / "recordings" / f"{case_id}.json").read_text())["tool_input"]


def evaluate(cases: list[dict], llm_for_case, thresholds: dict | None = None) -> dict:
    """llm_for_case(case) -> ResilientLLM. Renvoie métriques, détail par cas et verdict de la porte."""
    rows, tokens = [], [0, 0]
    outcomes = {}
    for case in cases:
        meter = NoopMeter()
        pages = list(enumerate(case["pages"], start=1))
        outcome = run_model_analysis(pages, False, llm_for_case(case), meter)
        rows.append(metrics.score_case(case, outcome))
        outcomes[case["id"]] = outcome
        tokens[0] += meter.input_tokens
        tokens[1] += meter.output_tokens
    m = metrics.aggregate(rows)
    return {"metrics": m, "cases": rows, "failures": metrics.gate(m, thresholds),
            "tokens": {"input": tokens[0], "output": tokens[1]}, "_outcomes": outcomes}


def offline_llm(case: dict, overrides: dict | None = None) -> ResilientLLM:
    rec = (overrides or {}).get(case["id"]) or load_recording(case["id"])
    return ResilientLLM([ReplayProvider(rec)], max_retries=0)
