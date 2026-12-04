"""Application settings loaded from environment variables.

All configuration comes from the environment (or a local .env file). No secrets
live in code. See .env.example for the full list of variables.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application settings.

    Payment gateway accounts are read separately from the environment by
    ``app.core.payment_config`` (variable names are dynamic: one block per
    account), so they are not fields here.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Environment ---
    ENVIRONMENT: str = "local"  # local | staging | production

    # --- Database ---
    # e.g. postgresql+psycopg://user:pass@localhost:5432/cinematic
    DATABASE_URL: str = "postgresql+psycopg://postgres:postgres@localhost:5432/cinematic"
    DB_POOL_SIZE: int = 3
    DB_MAX_OVERFLOW: int = 2

    # --- Auth / JWT ---
    JWT_SECRET: str = "change-me-in-env"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRY_HOURS: int = 8

    # --- Auth cookie policy ---
    # Default (lax/secure) is correct for same-registrable-domain production.
    # For cross-subdomain setups (e.g. GitHub Codespaces: *.app.github.dev),
    # set COOKIE_SAMESITE=none and COOKIE_SECURE=true so the admin login cookie
    # is sent on cross-site XHR. SameSite=None REQUIRES Secure=true.
    COOKIE_SAMESITE: str = "lax"  # lax | strict | none
    COOKIE_SECURE: bool = False

    # --- CORS (explicit allowlist; never "*") ---
    # Comma-separated list of allowed origins for the admin panel and customer site.
    CORS_ALLOWED_ORIGINS: str = "http://localhost:5173,http://localhost:4321"

    # --- Booking lifecycle ---
    PENDING_HOLD_MINUTES: int = 120
    # Minutes reserved after a booking's usable time for cleaning/preparation.
    # Applied when checking slot availability/overlap; invisible to customers.
    CLEANING_BUFFER_MINUTES: int = 30

    # --- Lead CRM (server-level only; not editable in the admin panel) ---
    # Leads with no activity for this many days are closed as "No response" by
    # the nightly auto-close job. 0 = never auto-close (the default).
    LEAD_AUTO_CLOSE_DAYS: int = Field(default=0, ge=0, le=365)
    # New leads not contacted within this many minutes are highlighted in red.
    LEAD_RESPONSE_ALERT_MINUTES: int = Field(default=10, ge=1, le=1440)

    # --- Manual payment (Phase 1) ---
    MANUAL_UPI_VPA: str = "cinematic@upi"

    # --- Online payments (payment gateway) ---
    # Which gateway account each branch uses comes from PAYMENT_ACCOUNT_* and
    # PAYMENT_BRANCH_ACCOUNTS (see app/core/payment_config.py); secrets live only
    # in the environment. With nothing configured every branch stays on the
    # built-in manual account (today's behaviour).
    # Minutes a pending online booking holds its slot while the customer pays.
    # Cashfree needs at least 5 minutes of order expiry.
    GATEWAY_HOLD_MINUTES: int = Field(default=15, ge=5, le=120)
    # Extra minutes after the hold for a payment already in flight to finish.
    GATEWAY_GRACE_MINUTES: int = Field(default=10, ge=0, le=120)
    # Smallest advance charged online, in paise (50000 = Rs 500).
    ONLINE_ADVANCE_MIN_PAISE: int = Field(default=50000, ge=0)
    # Public HTTPS addresses, needed once any gateway account is configured:
    # the customer site (checkout return page) and this API (each order's
    # webhook address). Validated at startup.
    PUBLIC_SITE_URL: str = ""
    PUBLIC_API_URL: str = ""

    # --- Meta ads server events (Conversions API) ---
    # The access token is a secret and lives only here (never in the database,
    # an API response or a log). Empty means server events stay off.
    META_CAPI_ACCESS_TOKEN: str = Field(default="", repr=False)
    META_GRAPH_API_VERSION: str = Field(default="v27.0", pattern=r"^v\d+\.\d+$")
    META_BATCH_SIZE: int = Field(default=20, ge=1, le=100)
    META_MAX_ATTEMPTS: int = Field(default=8, ge=1, le=20)
    # Capped at 10 seconds whatever is configured.
    META_REQUEST_TIMEOUT_SECONDS: float = Field(default=10, gt=0, le=10)

    # --- Email (transactional SMTP) ---
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "bookings@cinematiccelebration.in"
    BUSINESS_EMAIL: str = "owner@cinematiccelebration.in"

    # --- Cloudflare R2 (S3-compatible) ---
    R2_ENDPOINT_URL: str = ""
    R2_ACCESS_KEY_ID: str = ""
    R2_SECRET_ACCESS_KEY: str = ""
    R2_PUBLIC_BUCKET: str = "cinematic-public"
    R2_PRIVATE_BUCKET: str = "cinematic-backups"
    IMG_CDN_DOMAIN: str = "img.cinematiccelebration.in"

    # --- Local-dev image uploads (NON-PRODUCTION ONLY) ---
    # When R2 is not configured in a dev/Codespace environment, admin image
    # uploads fall back to local disk served by the API, so the catalog/themes
    # UI can be exercised without Cloudflare R2. This path is NEVER used in
    # production: it requires ENVIRONMENT != 'production' (see local_uploads_enabled).
    # Public base URL the browser uses to PUT/GET local uploads (the API origin).
    LOCAL_UPLOAD_BASE_URL: str = "http://localhost:8000"
    # Directory (relative to the api app cwd) where dev uploads are written.
    LOCAL_UPLOAD_DIR: str = "_dev_uploads"

    @property
    def cors_origins(self) -> list[str]:
        """Parse the comma-separated CORS allowlist into a list."""
        return [o.strip() for o in self.CORS_ALLOWED_ORIGINS.split(",") if o.strip()]

    @property
    def r2_configured(self) -> bool:
        """True when real R2 credentials/endpoint are present."""
        return bool(
            self.R2_ENDPOINT_URL
            and self.R2_ACCESS_KEY_ID
            and self.R2_SECRET_ACCESS_KEY
        )

    @property
    def local_uploads_enabled(self) -> bool:
        """Dev-only disk fallback: active when NOT production and R2 is unset.

        Hard guard: never enabled in production, even if R2 is somehow missing
        (production must have R2; a missing presign should fail loudly there).
        """
        return self.ENVIRONMENT != "production" and not self.r2_configured


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()


settings = get_settings()
