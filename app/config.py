from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "API DIAN UBL 2.1"
    database_url: str = "postgresql+psycopg://apidian:apidian@localhost:5432/apidian"
    storage_path: Path = BASE_DIR / "storage"

    # Web service DIAN (habilitación por defecto, igual que el proyecto PHP).
    dian_default_url: str = "https://vpfe-hab.dian.gov.co/WcfDianCustomerServices.svc"
    dian_timeout_seconds: int = 180
    # El proyecto PHP desactiva la verificación TLS; aquí queda activada por defecto.
    dian_verify_ssl: bool = True
    # Zona horaria de los documentos (IssueTime y SigningTime usan -05:00).
    timezone: str = "America/Bogota"

    # SMTP por defecto para enviar el ZIP al adquiriente; cada empresa puede tener el suyo (PUT /ubl2.1/config/email).
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_security: str = "starttls"  # starttls | ssl | none
    smtp_from_address: str | None = None
    smtp_from_name: str | None = None
    smtp_timeout_seconds: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()
