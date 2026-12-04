"""Admin Meta ads tracking settings (admin-only).

Router-level ``require_role("admin")`` so every endpoint here is admin-only by
default (staff and receptionists get 403).
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import CurrentUser, check_origin, require_role
from app.schemas.meta_tracking import (
    MetaConnectionResult,
    MetaEventSummary,
    MetaSettingsRead,
    MetaSettingsUpdate,
)
from app.services import meta_tracking as meta_service

router = APIRouter(
    prefix="/api/v1/admin/meta-tracking",
    tags=["admin-meta-tracking"],
    dependencies=[Depends(require_role("admin")), Depends(check_origin)],
)


@router.get("/settings", response_model=MetaSettingsRead)
def get_settings(db: Session = Depends(get_db)) -> MetaSettingsRead:
    return meta_service.get_settings(db)


@router.patch("/settings", response_model=MetaSettingsRead)
def update_settings(
    body: MetaSettingsUpdate,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role("admin")),
) -> MetaSettingsRead:
    return meta_service.update_settings(db, body, user_id=actor.id)


@router.post("/test-connection", response_model=MetaConnectionResult)
def check_connection(db: Session = Depends(get_db)) -> MetaConnectionResult:
    """Check the server's token against Meta; sends no customer event."""
    return meta_service.check_connection(db)


@router.get("/summary", response_model=MetaEventSummary)
def event_summary(db: Session = Depends(get_db)) -> MetaEventSummary:
    """Server events queued in the last 7 days, by status."""
    return meta_service.event_summary(db)
