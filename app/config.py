from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "development"
    database_url: str
    jwt_secret: str = Field(min_length=32)  # refuse de démarrer avec un secret faible
    jwt_expire_minutes: int = 30
    upload_dir: str = "./data/uploads"
    max_upload_mb: int = 20

    # ---- Étape 2 : stockage objet + file de tâches ------------------------
    # Par défaut : disque local, pas de file -> le comportement de l'étape 1
    # (et ses tests) reste identique tant qu'on n'active pas S3/SQS.
    storage_backend: Literal["local", "s3"] = "local"
    queue_backend: Literal["none", "sqs"] = "none"
    aws_region: str = "ca-central-1"
    aws_endpoint_url: str | None = None      # LocalStack en dev, vide en vrai AWS
    s3_bucket: str | None = None
    s3_kms_key_id: str | None = None         # vide => chiffrement SSE-S3 (AES256)
    sqs_queue_url: str | None = None
    presigned_url_ttl_seconds: int = 60

    # Worker d'extraction
    worker_max_attempts: int = 3
    worker_wait_seconds: int = 20            # long polling SQS
    max_pdf_pages: int = 500
    max_extracted_chars: int = 5_000_000

    # ---- Étape 3 : couche LLM ------------------------------------------------
    anthropic_api_key: SecretStr | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    # Chaîne de modèles dans l'ordre : le 1er est le principal, les suivants sont les replis.
    # Formats : "anthropic:<modèle>" ou "bedrock:<identifiant du modèle Bedrock>"
    llm_chain: str = "anthropic:claude-sonnet-5-5,anthropic:claude-haiku-5-5"
    llm_max_output_tokens: int = 4096
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2                 # réessais PAR modèle (donc 3 appels au maximum)
    llm_backoff_base_seconds: float = 1.0
    llm_max_input_chars: int = 300_000       # au-delà : le document est coupé à une frontière de page
    auto_analyze: bool = True                # lancer l'analyse dès que l'extraction est finie
    default_monthly_budget_usd: float = 10.0
    # Prix en dollars par million de tokens : {"modèle": [entrée, sortie]}. À VÉRIFIER sur la grille
    # tarifaire officielle ; un modèle absent de cette table est facturé au tarif prudent 15/75.
    model_prices: dict[str, tuple[float, float]] = {
        "claude-sonnet-5-5": (3.0, 15.0),
        "claude-haiku-5-5": (1.0, 5.0),
    }

    @property
    def llm_enabled(self) -> bool:
        return bool(self.anthropic_api_key) or "bedrock:" in self.llm_chain

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @model_validator(mode="after")
    def _check_aws_settings(self) -> "Settings":
        if self.storage_backend == "s3" and not self.s3_bucket:
            raise ValueError("S3_BUCKET is required when STORAGE_BACKEND=s3")
        if self.queue_backend == "sqs" and not self.sqs_queue_url:
            raise ValueError("SQS_QUEUE_URL is required when QUEUE_BACKEND=sqs")
        if self.env == "production":
            # Résidence des données : en production, uniquement des régions canadiennes
            if not self.aws_region.startswith("ca-"):
                raise ValueError("In production AWS_REGION must be a Canadian region (ca-*)")
            if self.storage_backend != "s3" or self.queue_backend != "sqs":
                raise ValueError("In production STORAGE_BACKEND=s3 and QUEUE_BACKEND=sqs are required")
        return self


settings = Settings()
