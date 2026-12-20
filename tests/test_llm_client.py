"""Client LLM : réessais, repli, correction de sortie, disjoncteur, budget. Aucun vrai appel réseau."""
import json

import httpx
import pytest
from botocore.exceptions import ClientError

from app.llm.client import CircuitBreaker, ResilientLLM
from app.llm.errors import BudgetExceeded, InvalidOutput, LLMUnavailable
from app.llm.providers import AnthropicProvider, BedrockProvider
from app.llm.schemas import DocumentAnalysis, tool_schema

VALID = {"document_type": "contract", "summary": "A supply contract.",
         "parties": [{"name": "Acme", "role": "supplier"}], "key_dates": [], "key_fields": [],
         "risk_flags": [{"clause_type": "termination", "severity": "high", "description": "One-sided.",
                         "quote": "Termination clause", "page": 2}]}
INVALID = {k: v for k, v in VALID.items() if k != "summary"}  # champ obligatoire manquant


def ok(payload=VALID):
    return httpx.Response(200, json={"content": [{"type": "tool_use", "name": "record_analysis", "input": payload}],
                                     "usage": {"input_tokens": 100, "output_tokens": 50}, "stop_reason": "tool_use"})


class FakeMeter:
    def __init__(self, fail_reserve=False):
        self.reserved, self.settled, self.fail_reserve = 0, [], fail_reserve

    def reserve(self, key, model, est_in, max_out):
        if self.fail_reserve:
            raise BudgetExceeded("limit")
        self.reserved += 1
        return key

    def settle(self, res, *, usage, status, error_code, latency_ms):
        self.settled.append((status, error_code))


def provider(handler, model="primary"):
    return AnthropicProvider(model, "k", client=httpx.Client(transport=httpx.MockTransport(handler)))


def make(*providers, **kw):
    sleeps = []
    llm = ResilientLLM(list(providers), max_retries=2, backoff_base=1.0, sleep=sleeps.append, **kw)
    return llm, sleeps


def run(llm, meter=None):
    return llm.run(system="SYS", user="USER", schema_model=DocumentAnalysis, tool_name="record_analysis",
                   meter=meter or FakeMeter())


def test_success_parses_and_validates():
    llm, _ = make(provider(lambda r: ok()))
    out = run(llm)
    assert out.parsed.parties[0].name == "Acme" and (out.input_tokens, out.output_tokens) == (100, 50)


def test_request_forces_the_tool_and_sends_key():
    seen = []
    def handler(r):
        seen.append((r.headers["x-api-key"], json.loads(r.content)))
        return ok()
    run(make(provider(handler))[0])
    key, body = seen[0]
    assert key == "k" and body["tool_choice"] == {"type": "tool", "name": "record_analysis"}
    assert "$ref" not in json.dumps(body["tools"][0]["input_schema"])


def test_429_is_retried_honouring_retry_after():
    calls = []
    def handler(r):
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "3"}) if len(calls) == 1 else ok()
    meter = FakeMeter()
    llm, sleeps = make(provider(handler))
    run(llm, meter)
    assert sleeps == [3.0] and [s[0] for s in meter.settled] == ["error", "ok"]


def test_falls_back_to_second_model_after_retries_exhausted():
    primary_calls = []
    def down(r):
        primary_calls.append(1)
        return httpx.Response(503)
    llm, sleeps = make(provider(down, "primary"), provider(lambda r: ok(), "fallback"))
    out = run(llm)
    assert out.model == "fallback" and len(primary_calls) == 3 and len(sleeps) == 2  # 1 essai + 2 réessais


def test_auth_error_is_not_retried_but_falls_back():
    calls = []
    def bad_key(r):
        calls.append(1)
        return httpx.Response(401)
    llm, sleeps = make(provider(bad_key, "primary"), provider(lambda r: ok(), "fallback"))
    assert run(llm).model == "fallback" and len(calls) == 1 and sleeps == []


def test_invalid_output_gets_one_repair_attempt_with_error_feedback():
    bodies = []
    def handler(r):
        bodies.append(json.loads(r.content))
        return ok(INVALID) if len(bodies) == 1 else ok()
    meter = FakeMeter()
    out = run(make(provider(handler))[0], meter)
    assert out.parsed.summary and "rejected by schema validation" in bodies[1]["system"]
    assert "summary" in bodies[1]["system"]
    assert [s[0] for s in meter.settled] == ["invalid_output", "ok"]  # les deux appels sont facturés/journalisés


def test_invalid_everywhere_is_permanent_error():
    calls = []
    def handler(r):
        calls.append(1)
        return ok(INVALID)
    llm, _ = make(provider(handler, "a"), provider(handler, "b"))
    with pytest.raises(InvalidOutput):
        run(llm)
    assert len(calls) == 4  # 2 essais par modèle, pas plus : on ne brûle pas d'argent en boucle


def test_everything_down_is_transient_error():
    llm, _ = make(provider(lambda r: httpx.Response(500), "a"), provider(lambda r: httpx.Response(529), "b"))
    with pytest.raises(LLMUnavailable):
        run(llm)


def test_timeout_and_network_errors_are_retried():
    calls = []
    def handler(r):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow")
        if len(calls) == 2:
            raise httpx.ConnectError("down")
        return ok()
    assert run(make(provider(handler))[0]).parsed


def test_circuit_breaker_skips_a_failing_model_then_recovers():
    now = [0.0]
    primary_calls = []
    def flaky(r):
        primary_calls.append(1)
        return httpx.Response(500)
    breaker = CircuitBreaker(threshold=3, cooldown=60, clock=lambda: now[0])
    llm = ResilientLLM([provider(flaky, "primary"), provider(lambda r: ok(), "fallback")],
                       max_retries=0, sleep=lambda s: None, breaker=breaker)
    for _ in range(5):
        run(llm)
    assert len(primary_calls) == 3  # après 3 échecs, le modèle principal n'est plus appelé
    now[0] = 61
    run(llm)
    assert len(primary_calls) == 4  # après le délai, on retente


def test_budget_exceeded_stops_before_any_http_call():
    calls = []
    llm, _ = make(provider(lambda r: calls.append(1) or ok()), provider(lambda r: calls.append(1) or ok()))
    with pytest.raises(BudgetExceeded):
        run(llm, FakeMeter(fail_reserve=True))
    assert calls == []


def test_truncated_output_is_rejected():
    def handler(r):
        return httpx.Response(200, json={"content": [], "usage": {"input_tokens": 10, "output_tokens": 4096},
                                         "stop_reason": "max_tokens"})
    with pytest.raises(InvalidOutput):
        run(make(provider(handler))[0])


def test_tool_schema_is_flat_and_keeps_constraints():
    s = tool_schema(DocumentAnalysis)
    assert "$ref" not in json.dumps(s) and "$defs" not in s
    assert s["properties"]["risk_flags"]["maxItems"] == 30


# ---- Bedrock ---------------------------------------------------------------

class FakeBedrock:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    def converse(self, **kw):
        self.requests.append(kw)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


BEDROCK_OK = {"output": {"message": {"content": [{"toolUse": {"name": "record_analysis", "input": VALID}}]}},
              "usage": {"inputTokens": 80, "outputTokens": 40}, "stopReason": "tool_use"}


def throttled():
    return ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "Converse")


def test_bedrock_provider_parses_tool_use_and_retries_throttling():
    fake = FakeBedrock([throttled(), BEDROCK_OK])
    llm, sleeps = make(BedrockProvider("some.model-id:0", "ca-central-1", client=fake))
    out = run(llm)
    assert out.provider == "bedrock" and out.input_tokens == 80 and len(sleeps) == 1
    req = fake.requests[0]
    assert req["toolConfig"]["toolChoice"] == {"tool": {"name": "record_analysis"}} and req["modelId"] == "some.model-id:0"


def test_bedrock_as_fallback_for_anthropic_api():
    llm, _ = make(provider(lambda r: httpx.Response(503)), BedrockProvider("m", "ca-central-1", client=FakeBedrock([BEDROCK_OK])))
    assert run(llm).provider == "bedrock"


def test_bedrock_access_denied_is_fatal_no_retry():
    denied = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "Converse")
    fake = FakeBedrock([denied])
    llm, sleeps = make(BedrockProvider("m", "ca-central-1", client=fake))
    with pytest.raises(LLMUnavailable):
        run(llm)
    assert len(fake.requests) == 1 and sleeps == []
