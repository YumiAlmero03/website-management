from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.core.dependencies import (
    extract_client_ip,
    get_social_integration_service,
    require_admin,
    require_csrf,
)
from app.schemas.social_integration import (
    FacebookAppCredentialsStatusResponse,
    FacebookAppCredentialsUpdateRequest,
    SocialIntegrationsOverviewResponse,
    SocialOAuthCompleteRequest,
    SocialOAuthConnectionResponse,
    SocialOAuthStartRequest,
    SocialOAuthStartResponse,
    SocialPublishingAccountResponse,
    SocialPublishingAccountUpdateRequest,
    WebsiteAssignmentRemoveResponse,
    WebsiteAssignmentUpdateRequest,
    WebsiteConnectAccountsRequest,
    WebsiteConnectAccountsResponse,
    WebsiteSocialAccountAssignmentResponse,
)
from app.services.auth_service import AuthenticatedSession
from app.services.social.service import SocialIntegrationService

router = APIRouter(tags=["Social Media Integrations"])


# ==============================================================================
# Settings > Social Media Integrations
# ==============================================================================
@router.get(
    "/social-integrations/overview",
    response_model=SocialIntegrationsOverviewResponse,
)
def get_social_integrations_overview(
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
    platform_key: str | None = Query(default=None),
) -> SocialIntegrationsOverviewResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.get_overview(platform_key=platform_key)


@router.put(
    "/social-integrations/facebook/app",
    response_model=FacebookAppCredentialsStatusResponse,
)
def save_facebook_app_credentials(
    payload: FacebookAppCredentialsUpdateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> FacebookAppCredentialsStatusResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.save_facebook_app_credentials(
        payload,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.post(
    "/social-integrations/oauth/start",
    response_model=SocialOAuthStartResponse,
)
def start_social_oauth(
    payload: SocialOAuthStartRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> SocialOAuthStartResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.start_oauth(
        payload,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.post(
    "/social-integrations/oauth/complete",
    response_model=SocialOAuthConnectionResponse,
)
def complete_social_oauth(
    payload: SocialOAuthCompleteRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> SocialOAuthConnectionResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.complete_oauth(
        payload,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.post(
    "/social-integrations/oauth-connections/{connection_id}/refresh",
    response_model=SocialOAuthConnectionResponse,
)
def refresh_social_oauth_connection(
    connection_id: int,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> SocialOAuthConnectionResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.refresh_oauth_connection(
        connection_id,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.post(
    "/social-integrations/oauth-connections/{connection_id}/test",
    response_model=SocialOAuthConnectionResponse,
)
def test_social_oauth_connection(
    connection_id: int,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> SocialOAuthConnectionResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.test_oauth_connection(
        connection_id,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.post(
    "/social-integrations/oauth-connections/{connection_id}/disconnect",
    response_model=SocialOAuthConnectionResponse,
)
def disconnect_social_oauth_connection(
    connection_id: int,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> SocialOAuthConnectionResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.disconnect_oauth_connection(
        connection_id,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.patch(
    "/social-integrations/accounts/{account_id}",
    response_model=SocialPublishingAccountResponse,
)
def update_social_publishing_account(
    account_id: int,
    payload: SocialPublishingAccountUpdateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> SocialPublishingAccountResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.update_publishing_account(
        account_id,
        payload,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


# ==============================================================================
# Websites > Select Website > Social Profiles > Connect Accounts
# ==============================================================================
@router.get(
    "/websites/{website_id}/social-accounts/available",
    response_model=list[SocialPublishingAccountResponse],
)
def list_available_social_accounts_for_website(
    website_id: int,
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
    platform_key: str | None = Query(default=None),
    search: str | None = Query(default=None),
) -> list[SocialPublishingAccountResponse]:
    response.headers["Cache-Control"] = "no-store"
    return service.list_available_accounts_for_website(
        website_id,
        platform_key=platform_key,
        search=search,
    )


@router.get(
    "/websites/{website_id}/social-accounts",
    response_model=list[WebsiteSocialAccountAssignmentResponse],
)
def list_website_social_accounts(
    website_id: int,
    response: Response,
    _admin: Annotated[AuthenticatedSession, Depends(require_admin)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> list[WebsiteSocialAccountAssignmentResponse]:
    response.headers["Cache-Control"] = "no-store"
    return service.list_website_assignments(website_id)


@router.put(
    "/websites/{website_id}/social-accounts",
    response_model=WebsiteConnectAccountsResponse,
)
def sync_website_social_accounts(
    website_id: int,
    payload: WebsiteConnectAccountsRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> WebsiteConnectAccountsResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.sync_website_connections(
        website_id,
        payload,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.patch(
    "/websites/{website_id}/social-accounts/{assignment_id}",
    response_model=WebsiteSocialAccountAssignmentResponse,
)
def update_website_social_account_assignment(
    website_id: int,
    assignment_id: int,
    payload: WebsiteAssignmentUpdateRequest,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> WebsiteSocialAccountAssignmentResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.update_website_assignment(
        website_id,
        assignment_id,
        payload,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )


@router.delete(
    "/websites/{website_id}/social-accounts/{assignment_id}",
    response_model=WebsiteAssignmentRemoveResponse,
)
def remove_website_social_account_assignment(
    website_id: int,
    assignment_id: int,
    request: Request,
    response: Response,
    admin: Annotated[AuthenticatedSession, Depends(require_csrf)],
    service: Annotated[SocialIntegrationService, Depends(get_social_integration_service)],
) -> WebsiteAssignmentRemoveResponse:
    response.headers["Cache-Control"] = "no-store"
    return service.remove_website_assignment(
        website_id,
        assignment_id,
        user_id=admin.user.id,
        ip_address=extract_client_ip(request),
    )
