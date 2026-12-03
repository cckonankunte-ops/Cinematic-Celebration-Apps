"""Public Meta tracking config (deliberately unauthenticated).

Returns only whether the pixel should load and its public Pixel ID. Cached for up
to a minute so the site is not slowed down, and so a settings change reaches
visitors within about a minute.
"""

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.ratelimit import limiter
from app.schemas.meta_tracking import MetaPublicConfig
from app.services import meta_tracking as meta_service

router = APIRouter(prefix="/api/v1/public/meta-tracking", tags=["public-meta-tracking"])


@router.get("/config", response_model=MetaPublicConfig)
@limiter.limit("60/minute")
def get_config(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> MetaPublicConfig:
    response.headers["Cache-Control"] = "public, max-age=60"
    return meta_service.public_config(db)
