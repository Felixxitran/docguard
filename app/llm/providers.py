"""Fournisseurs de modèles. Même interface pour tous : `complete()` renvoie l'objet JSON
produit via un appel d'outil forcé (tool use) + le nombre de tokens consommés."""
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from ..config import settings
from .errors import Fatal, Retryable


@dataclass
class RawResponse:
    tool_input: Any            # objet renvoyé par le modèle (non validé)
    input_tokens: int
    output_tokens: int
    stop_reason: str | None = None


class Provider(Protocol):
    name: str
    model: str

    @property
    def key(self) -> str: ...

    def complete(self, *, system: str, user: str, tool_name: str, tool_description: str,
                 schema: dict, max_tokens: int) -> RawResponse: ...


class AnthropicProvider:
    name = "anthropic"
    RETRYABLE = {408, 409, 429, 500, 502, 503, 504, 529}

    def __init__(self, model: str, api_key: str, base_url: str = "https://api.anthropic.com",
                 timeout: float = 60.0, client: httpx.Client | None = None):
        self.model = model
        self._key = api_key
        self.url = base_url.rstrip("/") + "/v1/messages"
        self.client = client or httpx.Client(timeout=timeout)

    @property
    def key(self) -> str:
        return f"{self.name}:{self.model}"

    def complete(self, *, system, user, tool_name, tool_description, schema, max_tokens) -> RawResponse:
        body = {
            "model": self.model, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": user}],
            "tools": [{"name": tool_name, "description": tool_description, "input_schema": schema}],
            "tool_choice": {"type": "tool", "name": tool_name},  # sortie structurée obligatoire
        }
        headers = {"x-api-key": self._key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        try:
            r = self.client.post(self.url, json=body, headers=headers)
        except httpx.TimeoutException:
            raise Retryable("timeout")
        except httpx.TransportError:
            raise Retryable("network_error")
        if r.status_code in self.RETRYABLE:
            try:
                ra = float(r.headers.get("retry-after", ""))
            except ValueError:
                ra = None
            raise Retryable(f"http_{r.status_code}", retry_after=ra)
        if r.status_code >= 400:
            raise Fatal(f"http_{r.status_code}")  # 400/401/403/404 : on ne réessaie pas
        data = r.json()
        tool_input = next((b.get("input") for b in data.get("content", []) if b.get("type") == "tool_use"), None)
        usage = data.get("usage", {})
        return RawResponse(tool_input, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)),
                           data.get("stop_reason"))


class BedrockProvider:
    """Claude via Amazon Bedrock (API Converse) : même plateforme AWS, région canadienne possible."""
    name = "bedrock"
    RETRYABLE = {"ThrottlingException", "ServiceUnavailableException", "ModelTimeoutException",
                 "InternalServerException", "ModelNotReadyException"}

    def __init__(self, model: str, region: str, client: Any | None = None):
        self.model = model
        if client is None:
            import boto3
            from botocore.config import Config
            client = boto3.client("bedrock-runtime", region_name=region,
                                  config=Config(retries={"max_attempts": 1}, read_timeout=60))
        self.client = client

    @property
    def key(self) -> str:
        return f"{self.name}:{self.model}"

    def complete(self, *, system, user, tool_name, tool_description, schema, max_tokens) -> RawResponse:
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            r = self.client.converse(
                modelId=self.model,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={"maxTokens": max_tokens},
                toolConfig={"tools": [{"toolSpec": {"name": tool_name, "description": tool_description,
                                                    "inputSchema": {"json": schema}}}],
                            "toolChoice": {"tool": {"name": tool_name}}},
            )
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "unknown")
            if code in self.RETRYABLE:
                raise Retryable(f"bedrock_{code}")
            raise Fatal(f"bedrock_{code}")
        except BotoCoreError:
            raise Retryable("network_error")
        blocks = r.get("output", {}).get("message", {}).get("content", [])
        tool_input = next((b["toolUse"]["input"] for b in blocks if "toolUse" in b), None)
        usage = r.get("usage", {})
        return RawResponse(tool_input, int(usage.get("inputTokens", 0)), int(usage.get("outputTokens", 0)),
                           r.get("stopReason"))


def build_chain() -> list[Provider]:
    """LLM_CHAIN="anthropic:modèle-principal,anthropic:modèle-secours" (ou bedrock:<id du modèle>)."""
    chain: list[Provider] = []
    for item in [x.strip() for x in settings.llm_chain.split(",") if x.strip()]:
        name, _, model = item.partition(":")
        if name == "anthropic" and settings.anthropic_api_key:
            chain.append(AnthropicProvider(model, settings.anthropic_api_key.get_secret_value(),
                                           settings.anthropic_base_url, settings.llm_timeout_seconds))
        elif name == "bedrock" and model:
            chain.append(BedrockProvider(model, settings.aws_region))
    return chain
