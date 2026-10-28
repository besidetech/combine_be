from pathlib import Path
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql+psycopg://combine_app@localhost:5432/electro"
    reference_dir: Path = Path(__file__).resolve().parents[1] / "data" / "reference"
    storage_dir: Path = Path("storage")
    auth_mode: Literal["keycloak", "local"] = "keycloak"
    local_auth_secret: SecretStr = SecretStr("")
    keycloak_url: str = "https://auth.besidetech.it"
    keycloak_realm: str = "electro-test"
    keycloak_client_id: str = "electro-api"
    keycloak_frontend_client_id: str = "electro-fe"
    cors_origins: list[str] = ["http://localhost:8081"]
    upload_limit_bytes: int = 10_000_000
    max_run_seconds: int = 900
    worker_poll_seconds: float = 1
    worker_lease_seconds: int = 60

    @model_validator(mode="after")
    def validate_local_auth(self):
        if self.auth_mode == "local" and len(self.local_auth_secret.get_secret_value()) < 32:
            raise ValueError("LOCAL_AUTH_SECRET deve contenere almeno 32 caratteri in modalità local")
        return self

    @property
    def issuer(self):
        return f"{self.keycloak_url.rstrip('/')}/realms/{self.keycloak_realm}"


settings = Settings()
