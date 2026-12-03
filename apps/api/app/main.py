"""FastAPI application factory and router registration.

Task 1 wires the app skeleton: logging, CORS (explicit allowlist), and the
health endpoint. Auth, public, and admin routers are registered in later tasks.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.payment_config import get_payment_config
from app.core.ratelimit import limiter
from app.routers import auth, dev_uploads
from app.routers.admin import analytics as admin_analytics
from app.routers.admin import bookings as admin_bookings
from app.routers.admin import catalog as admin_catalog
from app.routers.admin import coupons as admin_coupons
from app.routers.admin import leads as admin_leads
from app.routers.admin import meta_tracking as admin_meta_tracking
from app.routers.admin import payments as admin_payments
from app.routers.admin import sheets as admin_sheets
from app.routers.admin import users as admin_users
from app.routers.public import bookings as public_bookings
from app.routers.public import contact as public_contact
from app.routers.public import leads as public_leads
from app.routers.public import locations as public_locations
from app.routers.public import meta_tracking as public_meta_tracking
from app.routers.public import plans as public_plans
from app.routers.webhooks import gateway as webhooks_gateway

log = get_logger("app.main")


def _rebuild_schemas() -> None:
    """Resolve Pydantic forward references.

    Every module uses ``from __future__ import annotations``, so all type hints
    are strings. Pydantic v2 needs the models rebuilt (with the module globals
    in scope) before FastAPI can generate the OpenAPI schema, otherwise it
    raises "class-not-fully-defined". We import each schema module and rebuild
    every BaseModel subclass it defines.
    """
    import importlib
    import inspect

    from pydantic import BaseModel

    schema_modules = [
        "app.schemas.user",
        "app.schemas.catalog",
        "app.schemas.catalog_admin",
        "app.schemas.booking",
        "app.schemas.payment",
        "app.schemas.coupon",
        "app.schemas.sheets",
        "app.schemas.analytics",
        "app.schemas.lead",
    ]
    for module_name in schema_modules:
        module = importlib.import_module(module_name)
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseModel) and obj.__module__ == module_name:
                obj.model_rebuild()


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    configure_logging()
    _rebuild_schemas()
    # Validate the payment accounts now so a bad setting stops the API at
    # startup instead of failing a customer's payment later. Only the account
    # names are logged, never a secret.
    payment_config = get_payment_config()
    log.info(
        "payment_accounts_loaded",
        accounts=sorted(payment_config.accounts),
        default=payment_config.default_account,
        branches=dict(payment_config.branch_accounts),
    )

    app = FastAPI(
        title="Cinematic Celebration API",
        version="0.1.0",
        description="Booking platform API (Phase 1 — manual payments, no gateway).",
    )

    # Rate limiting (slowapi), keyed on the real client IP.
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)

    # Explicit CORS allowlist from env; credentials enabled; never "*".
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Let browsers cache preflight (OPTIONS) results for 10 minutes instead
        # of Chrome's 5 s default, saving a round trip on most POSTs.
        max_age=600,
    )

    register_exception_handlers(app)

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """Liveness/readiness probe for uptime monitoring."""
        return {"status": "ok"}

    app.include_router(auth.router)
    app.include_router(public_locations.router)
    app.include_router(public_plans.router)
    app.include_router(public_bookings.router)
    app.include_router(public_contact.router)
    app.include_router(public_leads.router)
    app.include_router(public_meta_tracking.router)
    app.include_router(admin_meta_tracking.router)
    app.include_router(webhooks_gateway.router)
    app.include_router(admin_catalog.router)
    app.include_router(admin_users.router)
    app.include_router(admin_bookings.router)
    app.include_router(admin_coupons.router)
    app.include_router(admin_leads.router)
    app.include_router(admin_payments.router)
    app.include_router(admin_sheets.router)
    app.include_router(admin_analytics.router)

    # Local-dev image uploads: only when R2 is unconfigured in a non-production
    # environment (e.g. a Codespace). Never mounted in production.
    if settings.local_uploads_enabled:
        app.include_router(dev_uploads.router)
        log.info("dev_uploads_enabled", upload_dir=settings.LOCAL_UPLOAD_DIR)

    log.info("app_created", environment=settings.ENVIRONMENT)
    return app


app = create_app()
