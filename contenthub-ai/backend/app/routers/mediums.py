from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import (
    get_article_publishing_service,
    get_backlink_indexing_service,
    get_db_session,
    require_admin,
    require_csrf,
)
from app.schemas.backlink_indexing import (
    BacklinkIndexingItem,
    MediumBacklinkAvailabilityResponse,
    MediumBacklinkCreateRequest,
)
from app.schemas.medium import (
    ManualTaskComplete,
    ManualTaskCreate,
    ManualTaskList,
    ManualTaskResponse,
    ManualTaskUpdate,
    MediumCategory,
    MediumCreate,
    MediumList,
    MediumPlatformCreate,
    MediumPlatformList,
    MediumPlatformResponse,
    MediumPlatformUpdate,
    MediumPublishedList,
    MediumResponse,
    MediumUpdate,
    PostingLimits,
    PostingTargetsResponse,
    PostType,
    PublishedSourceKind,
    ReservationCreate,
    ReservationList,
    ReservationResponse,
    SocialProfileLinkRequest,
    TelegraphMediumConfig,
)
from app.services.auth_service import AuthenticatedSession
from app.services.backlink_indexing.service import BacklinkIndexingManagerService
from app.services.editorial.article_publishing_service import ArticlePublishingService
from app.services.mediums import MediumService

router = APIRouter(prefix="/mediums", tags=["Mediums"])


def get_medium_service(db: Annotated[Session, Depends(get_db_session)]) -> MediumService:
    return MediumService(db)


Service = Annotated[MediumService, Depends(get_medium_service)]
PubService = Annotated[ArticlePublishingService, Depends(get_article_publishing_service)]
BacklinkService = Annotated[BacklinkIndexingManagerService, Depends(get_backlink_indexing_service)]
ReadAdmin = Annotated[AuthenticatedSession, Depends(require_admin)]
WriteAdmin = Annotated[AuthenticatedSession, Depends(require_csrf)]
TaskStatus = Literal["pending", "completed", "cancelled"]
RowLimit = Annotated[int, Query(ge=1, le=250)]


@router.get("", response_model=MediumList)
def list_mediums(
    _admin: ReadAdmin,
    service: Service,
    category: MediumCategory | None = None,
    website_id: Annotated[int | None, Query(gt=0)] = None,
    search: Annotated[str | None, Query(max_length=160)] = None,
    include_archived: bool = False,
    is_active: bool | None = None,
) -> MediumList:
    return MediumList(
        items=service.list_mediums(
            category=category,
            website_id=website_id,
            search=search.strip() if search else None,
            include_archived=include_archived,
            is_active=is_active,
        )
    )


@router.post("", response_model=MediumResponse, status_code=status.HTTP_201_CREATED)
def create_medium(data: MediumCreate, _admin: WriteAdmin, service: Service) -> MediumResponse:
    return service.create_medium(data)


@router.get("/platforms", response_model=MediumPlatformList)
def list_platforms(
    _admin: ReadAdmin,
    service: Service,
    category: MediumCategory | None = None,
) -> MediumPlatformList:
    return MediumPlatformList(items=service.list_platforms(category))


@router.post(
    "/platforms",
    response_model=MediumPlatformResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_platform(
    data: MediumPlatformCreate,
    _admin: WriteAdmin,
    service: Service,
) -> MediumPlatformResponse:
    return service.create_platform(data)


@router.patch("/platforms/{platform_id}", response_model=MediumPlatformResponse)
def update_platform(
    platform_id: int,
    data: MediumPlatformUpdate,
    _admin: WriteAdmin,
    service: Service,
) -> MediumPlatformResponse:
    return service.update_platform(platform_id, data)


@router.get("/manual-tasks", response_model=ManualTaskList)
def list_manual_tasks(
    _admin: ReadAdmin,
    service: Service,
    website_id: Annotated[int | None, Query(gt=0)] = None,
    status: TaskStatus | None = None,
    limit: RowLimit = 100,
) -> ManualTaskList:
    return ManualTaskList(
        items=service.list_manual_tasks(
            website_id=website_id,
            status=status,
            limit=limit,
        )
    )


@router.patch("/manual-tasks/{task_id}", response_model=ManualTaskResponse)
def update_manual_task(
    task_id: int,
    data: ManualTaskUpdate,
    _admin: WriteAdmin,
    service: Service,
) -> ManualTaskResponse:
    return service.update_manual_task(task_id, data)


@router.post("/manual-tasks/{task_id}/complete", response_model=ManualTaskResponse)
def complete_manual_task(
    task_id: int,
    data: ManualTaskComplete,
    _admin: WriteAdmin,
    service: Service,
) -> ManualTaskResponse:
    return service.finish_manual_task(task_id, completed=True, published_url=data.published_url)


@router.post("/manual-tasks/{task_id}/cancel", response_model=ManualTaskResponse)
def cancel_manual_task(
    task_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> ManualTaskResponse:
    return service.finish_manual_task(task_id, completed=False)


@router.get("/published", response_model=MediumPublishedList)
def list_published_items(
    _admin: ReadAdmin,
    service: Service,
    medium_id: Annotated[int | None, Query(gt=0)] = None,
    category: MediumCategory | None = None,
    source_kind: PublishedSourceKind | None = None,
    website_id: Annotated[int | None, Query(gt=0)] = None,
    post_type: PostType | None = None,
    search: Annotated[str | None, Query(max_length=160)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> MediumPublishedList:
    return service.list_published(
        medium_id=medium_id,
        category=category,
        source_kind=source_kind,
        website_id=website_id,
        post_type=post_type,
        search=search.strip() if search else None,
        page=page,
        page_size=page_size,
    )


@router.get("/{medium_id}", response_model=MediumResponse)
def get_medium(medium_id: int, _admin: ReadAdmin, service: Service) -> MediumResponse:
    return service.get_medium(medium_id)


@router.patch("/{medium_id}", response_model=MediumResponse)
def update_medium(
    medium_id: int,
    data: MediumUpdate,
    _admin: WriteAdmin,
    service: Service,
) -> MediumResponse:
    return service.update_medium(medium_id, data)


@router.post("/{medium_id}/archive", response_model=MediumResponse)
def archive_medium(medium_id: int, _admin: WriteAdmin, service: Service) -> MediumResponse:
    return service.archive_medium(medium_id)


@router.put("/{medium_id}/websites/{website_id}", response_model=MediumResponse)
def assign_medium(
    medium_id: int,
    website_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> MediumResponse:
    return service.assign(medium_id, website_id)


@router.delete("/{medium_id}/websites/{website_id}", response_model=MediumResponse)
def unassign_medium(
    medium_id: int,
    website_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> MediumResponse:
    return service.unassign(medium_id, website_id)


@router.put("/{medium_id}/websites/{website_id}/allocation", response_model=MediumResponse)
def allocate_medium(
    medium_id: int,
    website_id: int,
    data: PostingLimits,
    _admin: WriteAdmin,
    service: Service,
) -> MediumResponse:
    return service.set_allocation(medium_id, website_id, data)


@router.post("/{medium_id}/websites/{website_id}/social-profile", response_model=MediumResponse)
def link_social_profile(
    medium_id: int,
    website_id: int,
    data: SocialProfileLinkRequest,
    _admin: WriteAdmin,
    service: Service,
) -> MediumResponse:
    return service.link_social_profile(medium_id, website_id, data.profile_id)


@router.get("/{medium_id}/posting-targets", response_model=PostingTargetsResponse)
def posting_targets(
    medium_id: int,
    _admin: ReadAdmin,
    service: Service,
    day: Annotated[date | None, Query(alias="date")] = None,
    website_id: Annotated[int | None, Query(gt=0)] = None,
) -> PostingTargetsResponse:
    return service.posting_targets(medium_id, day, website_id)


@router.get("/{medium_id}/reservations", response_model=ReservationList)
def reservations(
    medium_id: int,
    _admin: ReadAdmin,
    service: Service,
    website_id: Annotated[int | None, Query(gt=0)] = None,
    limit: RowLimit = 100,
) -> ReservationList:
    return ReservationList(items=service.list_reservations(medium_id, website_id, limit))


@router.post(
    "/{medium_id}/reservations",
    response_model=ReservationResponse,
    status_code=status.HTTP_201_CREATED,
)
def reserve(
    medium_id: int,
    data: ReservationCreate,
    _admin: WriteAdmin,
    service: Service,
) -> ReservationResponse:
    row = service.reserve(
        medium_id,
        data.website_id,
        data.post_type,
        data.scheduled_at,
        data.idempotency_key,
        commit=True,
    )
    return service.reservation_response(row)


@router.post(
    "/{medium_id}/reservations/{reservation_id}/cancel", response_model=ReservationResponse
)
def cancel_reservation(
    medium_id: int,
    reservation_id: int,
    _admin: WriteAdmin,
    service: Service,
) -> ReservationResponse:
    return service.reservation_response(
        service.transition_reservation(
            medium_id,
            reservation_id,
            "cancelled",
            commit=True,
        )
    )


@router.get("/{medium_id}/published", response_model=MediumPublishedList)
def list_medium_published_items(
    medium_id: int,
    _admin: ReadAdmin,
    service: Service,
    source_kind: PublishedSourceKind | None = None,
    website_id: Annotated[int | None, Query(gt=0)] = None,
    post_type: PostType | None = None,
    search: Annotated[str | None, Query(max_length=160)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> MediumPublishedList:
    return service.list_published(
        medium_id=medium_id,
        ensure_medium_exists=True,
        source_kind=source_kind,
        website_id=website_id,
        post_type=post_type,
        search=search.strip() if search else None,
        page=page,
        page_size=page_size,
    )


@router.get("/{medium_id}/manual-tasks", response_model=ManualTaskList)
def medium_manual_tasks(
    medium_id: int,
    _admin: ReadAdmin,
    service: Service,
    website_id: Annotated[int | None, Query(gt=0)] = None,
    status: TaskStatus | None = None,
    limit: RowLimit = 100,
) -> ManualTaskList:
    return ManualTaskList(
        items=service.list_manual_tasks(
            medium_id=medium_id,
            website_id=website_id,
            status=status,
            limit=limit,
        )
    )


@router.put("/{medium_id}/telegraph", response_model=MediumResponse)
def configure_telegraph_medium(
    medium_id: int,
    data: TelegraphMediumConfig,
    _admin: WriteAdmin,
    service: Service,
    pub_service: PubService,
) -> MediumResponse:
    pub_service.configure_telegraph_medium(medium_id, data.model_dump(exclude_unset=True))
    return service.get_medium(medium_id)


@router.post("/{medium_id}/telegraph/create-account", response_model=MediumResponse)
def create_telegraph_medium_account(
    medium_id: int,
    _admin: WriteAdmin,
    service: Service,
    pub_service: PubService,
) -> MediumResponse:
    pub_service.create_telegraph_medium_account(medium_id)
    return service.get_medium(medium_id)


@router.post("/{medium_id}/telegraph/test", response_model=MediumResponse)
def test_telegraph_medium(
    medium_id: int,
    _admin: WriteAdmin,
    service: Service,
    pub_service: PubService,
) -> MediumResponse:
    pub_service.test_telegraph_medium(medium_id)
    return service.get_medium(medium_id)


@router.post(
    "/{medium_id}/manual-tasks",
    response_model=ManualTaskResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_manual_task(
    medium_id: int,
    data: ManualTaskCreate,
    _admin: WriteAdmin,
    service: Service,
) -> ManualTaskResponse:
    return service.create_manual_task(medium_id, data)


@router.get(
    "/{medium_id}/backlink-availability",
    response_model=MediumBacklinkAvailabilityResponse,
)
def get_medium_backlink_availability(
    medium_id: int,
    _admin: ReadAdmin,
    backlink_service: BacklinkService,
) -> MediumBacklinkAvailabilityResponse:
    return backlink_service.get_medium_backlink_availability(medium_id)


@router.post(
    "/{medium_id}/backlinks",
    response_model=BacklinkIndexingItem,
    status_code=status.HTTP_201_CREATED,
)
def create_medium_backlink(
    medium_id: int,
    data: MediumBacklinkCreateRequest,
    _admin: WriteAdmin,
    backlink_service: BacklinkService,
) -> BacklinkIndexingItem:
    return backlink_service.create_medium_backlink(medium_id, data)
