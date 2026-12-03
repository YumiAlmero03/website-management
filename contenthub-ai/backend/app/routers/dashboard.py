from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.dependencies import (
    get_dashboard_service,
    get_db_session,
    get_settings_service,
    require_admin,
)
from app.schemas.daily_activity import DailyActivityResponse
from app.schemas.dashboard import DashboardSummaryResponse
from app.services.auth_service import AuthenticatedSession
from app.services.daily_activity import build_daily_activity
from app.services.dashboard_service import DashboardService
from app.services.settings_service import SettingsService

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


@router.get("/summary", response_model=DashboardSummaryResponse)
def get_dashboard_summary(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    website_id: int | None = Query(default=None, ge=1),
    category_id: int | None = Query(default=None, ge=1),
) -> DashboardSummaryResponse:
    return dashboard_service.get_summary(website_id=website_id, category_id=category_id)

@router.get("/daily-activity", response_model=DailyActivityResponse)
def get_daily_activity(
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db_session)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
    website_id: int | None = Query(default=None, ge=1),
    category_id: int | None = Query(default=None, ge=1),
) -> DailyActivityResponse:
    effective = settings_service.get_effective_map()
    timezone = str(effective.get("app.timezone", "Asia/Manila"))
    return build_daily_activity(
        db, timezone=timezone, website_id=website_id, category_id=category_id
    )
