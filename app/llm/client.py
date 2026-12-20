"""Client résilient : réessais avec backoff, disjoncteur, repli sur un 2e modèle,
validation du schéma avec une tentative de correction, et mesure du coût de chaque appel."""
import logging
import math
import random
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from pydantic import BaseModel, ValidationError

from ..config import settings
from .errors import Fatal, InvalidOutput, LLMUnavailable, Retryable
from .providers import Provider, RawResponse, build_chain
from .schemas import tool_schema

log = logging.getLogger("docguard.llm")


class Meter(Protocol):
    """Réserve le budget AVANT chaque appel, puis règle le coût réel et journalise APRÈS."""
    def reserve(self, provider_key: str, model: str, est_input_tokens: int, max_output_tokens: int): ...
    def settle(self, reservation, *, usage: tuple[int, int] | None, status: str,
               error_code: str | None, latency_ms: int) -> None: ...


class CircuitBreaker:
    """Après `threshold` échecs consécutifs d'un modèle, on l'ignore `cooldown` secondes
    (évite de marteler un service en panne et d'attendre des timeouts à chaque document)."""
    def __init__(self, threshold: int = 5, cooldown: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.threshold, self.cooldown, self.clock = threshold, cooldown, clock
        self.failures: dict[str, int] = {}
        self.opened_at: dict[str, float] = {}

    def is_open(self, key: str) -> bool:
        t = self.opened_at.get(key)
        if t is None:
            return False
        if self.clock() - t >= self.cooldown:  # demi-ouvert : on retente
            del self.opened_at[key]
            self.failures[key] = self.threshold - 1
            return False
        return True

    def success(self, key: str) -> None:
        self.failures[key] = 0

    def failure(self, key: str) -> None:
        self.failures[key] = self.failures.get(key, 0) + 1
        if self.failures[key] >= self.threshold:
            self.opened_at[key] = self.clock()


@dataclass
class LLMResult:
    parsed: BaseModel
    provider: str
    model: str
    input_tokens: int
    output_tokens: int


def _error_summary(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:8])[:800]


class ResilientLLM:
    def __init__(self, providers: list[Provider], *, max_retries: int | None = None,
                 backoff_base: float | None = None, backoff_cap: float = 20.0,
                 sleep: Callable[[float], None] = time.sleep, breaker: CircuitBreaker | None = None):
        self.providers = providers
        self.max_retries = settings.llm_max_retries if max_retries is None else max_retries
        self.backoff_base = settings.llm_backoff_base_seconds if backoff_base is None else backoff_base
        self.backoff_cap, self.sleep = backoff_cap, sleep
        self.breaker = breaker or CircuitBreaker()

    def _delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, self.backoff_cap)
        return min(self.backoff_cap, self.backoff_base * 2 ** attempt) * random.uniform(0.5, 1.0)

    def _call(self, p: Provider, meter: Meter, system: str, user: str, schema_model: type[BaseModel],
              tool_name: str, max_tokens: int):
        """Un modèle, avec réessais sur erreurs temporaires. Renvoie (réponse, réservation, durée ms)."""
        schema = tool_schema(schema_model)
        est_in = math.ceil((len(system) + len(user) + len(str(schema))) / 3)  # estimation prudente
        for attempt in range(self.max_retries + 1):
            res = meter.reserve(p.key, p.model, est_in, max_tokens)  # lève BudgetExceeded : on s'arrête net
            t0 = time.monotonic()
            try:
                raw = p.complete(system=system, user=user, tool_name=tool_name,
                                 tool_description="Record the structured analysis of the document.",
                                 schema=schema, max_tokens=max_tokens)
                return raw, res, int((time.monotonic() - t0) * 1000)
            except Retryable as e:
                meter.settle(res, usage=None, status="error", error_code=e.code,
                             latency_ms=int((time.monotonic() - t0) * 1000))
                self.breaker.failure(p.key)
                log.warning("retryable error model=%s code=%s attempt=%d", p.key, e.code, attempt)
                if attempt == self.max_retries or self.breaker.is_open(p.key):
                    raise
                self.sleep(self._delay(attempt, e.retry_after))
            except Fatal as e:
                meter.settle(res, usage=None, status="error", error_code=e.code,
                             latency_ms=int((time.monotonic() - t0) * 1000))
                self.breaker.failure(p.key)
                raise
        raise AssertionError("unreachable")

    def run(self, *, system: str, user: str, schema_model: type[BaseModel], tool_name: str,
            meter: Meter, max_tokens: int | None = None) -> LLMResult:
        max_tokens = max_tokens or settings.llm_max_output_tokens
        reasons: list[str] = []
        for p in self.providers:
            if self.breaker.is_open(p.key):
                reasons.append(f"{p.key}:circuit_open")
                continue
            hint = ""
            for validation_try in range(2):  # essai normal + UNE tentative de correction
                try:
                    raw, res, latency = self._call(p, meter, system + hint, user, schema_model, tool_name, max_tokens)
                except (Retryable, Fatal) as e:
                    reasons.append(f"{p.key}:{e.code}")
                    break  # on passe au modèle suivant
                usage = (raw.input_tokens, raw.output_tokens)
                try:
                    parsed = schema_model.model_validate(raw.tool_input)
                except ValidationError as e:
                    meter.settle(res, usage=usage, status="invalid_output", error_code="schema_validation",
                                 latency_ms=latency)  # ces tokens ont été facturés
                    self.breaker.success(p.key)  # le service fonctionne, c'est la sortie qui est mauvaise
                    reasons.append(f"{p.key}:invalid_output")
                    hint = ("\n\nYour previous answer was rejected by schema validation: "
                            f"{_error_summary(e)}. Call the tool again with a corrected, complete answer.")
                    continue
                meter.settle(res, usage=usage, status="ok", error_code=None, latency_ms=latency)
                self.breaker.success(p.key)
                return LLMResult(parsed, p.name, p.model, *usage)
        log.error("all providers failed: %s", reasons)
        if reasons and all(r.endswith(":invalid_output") for r in reasons):
            raise InvalidOutput("; ".join(reasons))
        raise LLMUnavailable("; ".join(reasons) or "no provider configured")


_instance: ResilientLLM | None = None


def get_llm() -> ResilientLLM:
    """Instance partagée (le disjoncteur doit se souvenir des pannes entre deux documents)."""
    global _instance
    if _instance is None:
        _instance = ResilientLLM(build_chain())
    return _instance


def reset_llm() -> None:
    global _instance
    _instance = None
