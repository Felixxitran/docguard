"""Format de sortie imposé au modèle. Le même schéma sert à (1) dire au modèle quoi produire
et (2) valider ce qu'il a produit : on ne fait jamais confiance à la sortie brute."""
from typing import Any, Literal

from pydantic import BaseModel, Field

RiskType = Literal["liability", "termination", "auto_renewal", "indemnification", "confidentiality",
                   "payment_terms", "governing_law", "data_protection", "ip_assignment",
                   "non_compete", "other"]


class Party(BaseModel):
    name: str = Field(max_length=200)
    role: str | None = Field(default=None, max_length=100)


class KeyDate(BaseModel):
    label: str = Field(max_length=100)
    date: str = Field(max_length=50, description="ISO 8601 (YYYY-MM-DD) if unambiguous, else as written")


class KeyField(BaseModel):
    name: str = Field(max_length=100)
    value: str = Field(max_length=500)
    page: int | None = Field(default=None, ge=1)


class RiskFlag(BaseModel):
    clause_type: RiskType
    severity: Literal["low", "medium", "high"]
    description: str = Field(max_length=500, description="Why this clause is risky, in one or two sentences")
    quote: str = Field(max_length=400, description="Exact words copied from the document, no paraphrase")
    page: int | None = Field(default=None, ge=1)


class DocumentAnalysis(BaseModel):
    document_type: Literal["contract", "identity_document", "compliance_report", "invoice", "other"]
    summary: str = Field(max_length=1500)
    parties: list[Party] = Field(default_factory=list, max_length=20)
    key_dates: list[KeyDate] = Field(default_factory=list, max_length=30)
    key_fields: list[KeyField] = Field(default_factory=list, max_length=40)
    risk_flags: list[RiskFlag] = Field(default_factory=list, max_length=30)


def tool_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Schéma JSON "à plat" (sans $ref) : accepté partout, y compris par Bedrock."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)
