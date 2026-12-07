from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.core.dependencies import require_admin
from app.schemas.cron import CronStatus
from app.services.auth_service import AuthenticatedSession
from app.services.monitoring.cron import get_cron_status

router = APIRouter(prefix="/cron", tags=["Cron"])


@router.get("", response_model=CronStatus)
def cron_status(
    request: Request,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
) -> CronStatus:
    state = request.app.state
    task = getattr(state, "indexing_scheduler_task", None)
    active = task is not None and not task.done()
    sub_task = getattr(state, "google_submission_scheduler_task", None)
    sub_active = sub_task is not None and not sub_task.done()
    return get_cron_status(
        state.settings,
        scheduler_check=getattr(state, "indexing_scheduler_check", None) if active else None,
        scheduler_running=active and getattr(state, "indexing_scheduler_running", False),
        submission_scheduler_check=(
            getattr(state, "google_submission_scheduler_check", None) if sub_active else None
        ),
        submission_scheduler_running=(
            sub_active and getattr(state, "google_submission_scheduler_running", False)
        ),
    )
