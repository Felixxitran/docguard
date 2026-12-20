from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from .llm.schemas import DocumentAnalysis


def _check_password(v: str) -> str:
    if len(v.encode()) > 72:  # limite de bcrypt
        raise ValueError("password too long (max 72 bytes)")
    return v


class SignupIn(BaseModel):
    organization: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=12)
    _pw = field_validator("password")(_check_password)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=72)


class UserCreateIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12)
    role: Literal["admin", "reviewer", "viewer"] = "viewer"
    _pw = field_validator("password")(_check_password)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class MeOut(BaseModel):
    user_id: UUID
    tenant_id: UUID
    role: str


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    filename: str
    size_bytes: int
    sha256: str
    status: str
    created_at: datetime
    page_count: int | None = None
    error: str | None = None
    analysis_status: str = "none"
    analysis_error: str | None = None


class PageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    page_number: int
    text: str


class DocumentTextOut(BaseModel):
    document_id: UUID
    page_count: int
    pages: list[PageOut]


class DownloadUrlOut(BaseModel):
    url: str
    expires_in: int


class AnalysisOut(BaseModel):
    id: UUID
    document_id: UUID
    created_at: datetime
    provider: str
    model: str
    prompt_version: str
    cost_usd: float
    truncated: bool
    needs_human_review: bool
    security_flags: list[dict] = []
    result: dict


class BudgetOut(BaseModel):
    month: str
    limit_usd: float
    spent_usd: float
    remaining_usd: float
    calls: int


class BudgetIn(BaseModel):
    monthly_limit_usd: float = Field(ge=0, le=100000)


class ReviewIn(BaseModel):
    analysis_id: UUID                                  # l'analyse que l'humain a réellement vue
    decision: Literal["approved", "corrected", "rejected"]
    corrected_result: DocumentAnalysis | None = None   # obligatoire si "corrected"
    comment: str | None = Field(default=None, max_length=2000)
    acknowledge_warnings: bool = False                 # obligatoire pour approuver une analyse signalée


class ReviewOut(BaseModel):
    id: UUID
    document_id: UUID
    analysis_id: UUID
    reviewer_id: UUID
    decision: str
    final_result: dict | None
    comment: str | None
    created_at: datetime


class ReviewQueueItem(BaseModel):
    document_id: UUID
    filename: str
    analysis_id: UUID
    created_at: datetime
    needs_human_review: bool
    unverified_quotes: int
    security_flag_count: int
    high_risk_count: int
