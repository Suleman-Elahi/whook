import os
from dotenv import load_dotenv

load_dotenv()

DEFAULT_SECRET_KEY = "change-this-secret-key-in-production"


class Settings:
    """Application settings"""

    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", "postgresql://webhook_user:webhook_pass@localhost:5432/webhooks_db")
    DB_POOL_SIZE: int = int(os.getenv("DB_POOL_SIZE", "10"))
    DB_MAX_OVERFLOW: int = int(os.getenv("DB_MAX_OVERFLOW", "20"))

    # Redis
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

    # Application
    APP_HOST: str = os.getenv("APP_HOST", "0.0.0.0")
    APP_PORT: int = int(os.getenv("APP_PORT", "5000"))
    DEBUG: bool = os.getenv("DEBUG", "False").lower() == "true"
    # Public base URL used when showing/copying webhook URLs.
    # Falls back to the incoming request's base URL when empty.
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

    # Ingestion limits
    MAX_BODY_BYTES: int = int(os.getenv("MAX_BODY_BYTES", str(1024 * 1024)))
    RATE_LIMIT_PER_MINUTE: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "120"))
    MAX_DESTINATIONS: int = int(os.getenv("MAX_DESTINATIONS", "10"))
    MAX_TRANSFORM_SCRIPT_CHARS: int = int(os.getenv("MAX_TRANSFORM_SCRIPT_CHARS", "20000"))
    FORWARD_TIMEOUT_SECONDS: int = int(os.getenv("FORWARD_TIMEOUT_SECONDS", "10"))
    TRANSFORM_TIMEOUT_SECONDS: int = int(os.getenv("TRANSFORM_TIMEOUT_SECONDS", "5"))

    # Delivery retries (transient failures only: timeouts, 429, 5xx)
    # Delays are exponential: base * 2^(attempt-1), capped, with up to 25% jitter.
    FORWARD_MAX_ATTEMPTS: int = int(os.getenv("FORWARD_MAX_ATTEMPTS", "3"))
    FORWARD_RETRY_BASE_DELAY: float = float(os.getenv("FORWARD_RETRY_BASE_DELAY", "1.0"))
    FORWARD_RETRY_MAX_DELAY: float = float(os.getenv("FORWARD_RETRY_MAX_DELAY", "30"))

    # Security
    SECRET_KEY: str = os.getenv("SECRET_KEY", DEFAULT_SECRET_KEY)

    # Google OAuth
    GOOGLE_CLIENT_ID: str = os.getenv("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET: str = os.getenv("GOOGLE_CLIENT_SECRET", "")
    REDIRECT_URI: str = os.getenv("REDIRECT_URI", "http://localhost:5000/auth/callback")

    # Data Retention
    WEBHOOK_RETENTION_DAYS: int = int(os.getenv("WEBHOOK_RETENTION_DAYS", "30"))

    @property
    def uses_default_secret(self) -> bool:
        return self.SECRET_KEY == DEFAULT_SECRET_KEY


settings = Settings()
