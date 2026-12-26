from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from app.config import Settings
from app.models.base import utc_now_naive
from app.services.publishers.base import TrustedPublisherHttpClient, classify_http_failure
from app.services.publishers.exceptions import PublisherError
from app.services.social.base import (
    DiscoveredBusiness,
    DiscoveredPublishingAccount,
    DiscoveredUser,
    OAuthConnectionTestResult,
    OAuthExchangeDiscoveryResult,
    SocialProviderMetadata,
)

FB_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
PUBLISH_TASKS = frozenset({"CREATE_CONTENT", "MANAGE", "ADVERTISE"})
REQUIRED_PAGE_PUBLISH_SCOPES = ("pages_show_list", "pages_read_engagement", "pages_manage_posts")


class FacebookSocialIntegrationAdapter:
    """Centralized Meta Graph API (v27.0) OAuth, Business Portfolio, and Page discovery adapter."""

    allowed_hosts = frozenset({"graph.facebook.com", "www.facebook.com"})
    api_version = "v27.0"
    metadata = SocialProviderMetadata(
        platform_key="facebook",
        display_name="Facebook",
        auth_method="oauth2",
        supports_businesses=True,
        implemented=True,
        status_label="Active (Meta Graph API v27.0)",
        required_scopes=REQUIRED_PAGE_PUBLISH_SCOPES,
        optional_scopes=("business_management",),
        api_version="v27.0",
        notes=(
            "Supports multiple simultaneous Facebook user accounts, Meta Business Portfolios "
            "(/me/businesses), business-owned Pages, client Pages, and directly managed Pages. "
            "Publishing requires a Page Access Token with pages_manage_posts and "
            "pages_read_engagement."
        ),
    )

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.http = TrustedPublisherHttpClient(
            allowed_hosts=self.allowed_hosts,
            transport=transport,
        )

    def build_authorize_url(
        self,
        *,
        app_id: str,
        redirect_uri: str,
        state: str,
        include_business_pages: bool = True,
    ) -> tuple[str, list[str]]:
        clean_app_id = app_id.strip()
        if not clean_app_id:
            raise PublisherError(
                "Meta App ID is required before starting Facebook OAuth.",
                error_category="invalid_credentials",
                code="FB_APP_ID_MISSING",
            )
        scopes = list(REQUIRED_PAGE_PUBLISH_SCOPES)
        if include_business_pages and "business_management" not in scopes:
            scopes.append("business_management")
        params = urlencode(
            {
                "client_id": clean_app_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "response_type": "code",
                "scope": ",".join(scopes),
                "auth_type": "rerequest",
            }
        )
        return f"https://www.facebook.com/{self.api_version}/dialog/oauth?{params}", scopes

    def _edge(self, path: str, fields: str, token: str) -> Iterator[dict[str, Any]]:
        """Cursor-paginated Graph edge traversal; token is only sent to graph.facebook.com."""
        params: dict[str, str] = {"fields": fields, "limit": "100"}
        seen_cursors: set[str] = set()
        while True:
            resp = self.http.request(
                "GET",
                f"https://graph.facebook.com/{self.api_version}/{path}",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code != 200:
                raise classify_http_failure(resp)
            try:
                body = resp.json()
            except ValueError as exc:
                raise PublisherError(
                    "Facebook returned an invalid JSON payload during asset discovery.",
                    error_category="provider_outage",
                    code="FB_INVALID_LIST",
                ) from exc
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise PublisherError(
                    "Facebook returned an unexpected asset list structure.",
                    error_category="provider_outage",
                    code="FB_INVALID_LIST",
                )
            for row in body["data"]:
                if isinstance(row, dict):
                    yield row
            paging = body.get("paging")
            if not isinstance(paging, dict) or not paging.get("next"):
                return
            cursors = paging.get("cursors")
            after = cursors.get("after") if isinstance(cursors, dict) else None
            if not after:
                query = parse_qs(urlsplit(str(paging["next"])).query)
                after = next(iter(query.get("after", [])), None)
            if not isinstance(after, str) or not after or after in seen_cursors:
                return
            seen_cursors.add(after)
            params["after"] = after

    def _fetch_me(self, user_token: str) -> DiscoveredUser:
        resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/me",
            params={"fields": "id,name,email,picture.type(large)"},
            headers={"Authorization": f"Bearer {user_token}"},
        )
        if resp.status_code != 200:
            raise classify_http_failure(resp)
        data = resp.json() if resp.content else {}
        ext_id = str(data.get("id") or "").strip()
        if not ext_id:
            raise PublisherError(
                "Facebook /me response did not return a user ID.",
                error_category="invalid_credentials",
                code="FB_USER_MISSING",
            )
        pic = ((data.get("picture") or {}).get("data") or {}).get("url")
        return DiscoveredUser(
            external_user_id=ext_id,
            account_name=str(data.get("name") or f"Facebook User {ext_id}").strip(),
            account_email=str(data.get("email") or "").strip() or None,
            profile_image_url=str(pic).strip() if isinstance(pic, str) and pic.strip() else None,
        )

    def _fetch_permissions_and_expiry(
        self,
        *,
        user_token: str,
        app_id: str | None = None,
        app_secret: str | None = None,
        include_business_pages: bool = True,
    ) -> tuple[list[str], list[str], datetime | None, bool]:
        granted: list[str] = []
        expires_at: datetime | None = None
        is_valid = True

        # 1. Inspect actual granted permissions via /me/permissions
        try:
            perm_resp = self.http.request(
                "GET",
                f"https://graph.facebook.com/{self.api_version}/me/permissions",
                headers={"Authorization": f"Bearer {user_token}"},
            )
            if perm_resp.status_code == 200 and perm_resp.content:
                rows = (perm_resp.json() or {}).get("data") or []
                for row in rows:
                    if isinstance(row, dict) and row.get("status") == "granted":
                        perm = str(row.get("permission") or "").strip()
                        if perm and perm not in granted:
                            granted.append(perm)
        except PublisherError:
            pass

        # 2. Inspect token validity, scopes, and expiration via /debug_token when app creds exist
        if app_id and app_secret:
            try:
                dbg = self.http.request(
                    "GET",
                    f"https://graph.facebook.com/{self.api_version}/debug_token",
                    params={
                        "input_token": user_token,
                        "access_token": f"{app_id.strip()}|{app_secret.strip()}",
                    },
                )
                if dbg.status_code == 200 and dbg.content:
                    ddata = (dbg.json() or {}).get("data") or {}
                    is_valid = bool(ddata.get("is_valid", True))
                    for scope in ddata.get("scopes") or []:
                        s = str(scope).strip()
                        if s and s not in granted:
                            granted.append(s)
                    exp_ts = int(ddata.get("expires_at") or 0)
                    if exp_ts > 0:
                        expires_at = datetime.fromtimestamp(exp_ts, tz=UTC).replace(tzinfo=None)
            except PublisherError:
                pass

        expected = list(REQUIRED_PAGE_PUBLISH_SCOPES)
        if include_business_pages:
            expected.append("business_management")
        missing = [scope for scope in expected if scope not in granted]
        return granted, missing, expires_at, is_valid

    def _fetch_direct_page_token(self, page_id: str, user_token: str) -> str | None:
        if not FB_ID_RE.fullmatch(page_id):
            return None
        try:
            resp = self.http.request(
                "GET",
                f"https://graph.facebook.com/{self.api_version}/{page_id}",
                params={"fields": "id,access_token,link,category,picture.type(large)"},
                headers={"Authorization": f"Bearer {user_token}"},
            )
            if resp.status_code != 200 or not resp.content:
                return None
            data = resp.json()
            if isinstance(data, dict):
                token = str(data.get("access_token") or "").strip()
                if token and token != user_token:
                    return token
        except (PublisherError, ValueError):
            return None
        return None

    def discover_assets(
        self,
        *,
        user_access_token: str,
        app_id: str | None = None,
        app_secret: str | None = None,
        include_business_pages: bool = True,
    ) -> tuple[
        list[DiscoveredBusiness],
        list[DiscoveredPublishingAccount],
        list[str],
        list[str],
        list[str],
        datetime | None,
    ]:
        granted, missing, expires_at, is_valid = self._fetch_permissions_and_expiry(
            user_token=user_access_token,
            app_id=app_id,
            app_secret=app_secret,
            include_business_pages=include_business_pages,
        )
        if not is_valid:
            raise PublisherError(
                "Facebook user OAuth token is no longer valid. Reauthorize this Facebook account.",
                error_category="expired_credentials",
                code="FB_TOKEN_INVALID",
            )

        warnings: list[str] = []
        businesses_by_id: dict[str, DiscoveredBusiness] = {}
        pages_by_id: dict[str, DiscoveredPublishingAccount] = {}

        def _extract_pic(row: dict[str, Any]) -> str | None:
            pic = ((row.get("picture") or {}).get("data") or {}).get("url")
            return str(pic).strip() if isinstance(pic, str) and pic.strip() else None

        def _merge_page(
            row: dict[str, Any],
            *,
            relationship: str,
            business_ext_id: str | None = None,
        ) -> None:
            page_id = str(row.get("id") or "").strip()
            if not FB_ID_RE.fullmatch(page_id):
                return
            name = str(row.get("name") or page_id).strip()
            link = str(row.get("link") or "").strip() or f"https://www.facebook.com/{page_id}"
            category = str(row.get("category") or "").strip() or None
            pic = _extract_pic(row)
            raw_tasks = row.get("tasks")
            tasks = (
                [str(t).strip() for t in raw_tasks if str(t).strip()]
                if isinstance(raw_tasks, list)
                else []
            )
            page_token = str(row.get("access_token") or "").strip() or None
            if page_token == user_access_token:
                page_token = None

            existing = pages_by_id.get(page_id)
            if existing is None:
                existing = DiscoveredPublishingAccount(
                    external_account_id=page_id,
                    account_name=name,
                    account_type="facebook_page",
                    profile_url=link,
                    profile_image_url=pic,
                    category=category,
                    relationship_type=relationship,
                    business_external_ids=[business_ext_id] if business_ext_id else [],
                    page_access_token=page_token,
                    tasks=tasks,
                    granted_permissions=list(granted),
                )
                pages_by_id[page_id] = existing
            else:
                if name and existing.account_name == page_id:
                    existing.account_name = name
                if pic and not existing.profile_image_url:
                    existing.profile_image_url = pic
                if category and not existing.category:
                    existing.category = category
                if link and existing.profile_url == f"https://www.facebook.com/{page_id}":
                    existing.profile_url = link
                if page_token and not existing.page_access_token:
                    existing.page_access_token = page_token
                for t in tasks:
                    if t not in existing.tasks:
                        existing.tasks.append(t)
                if business_ext_id and business_ext_id not in existing.business_external_ids:
                    existing.business_external_ids.append(business_ext_id)
                if existing.relationship_type == "direct" and relationship != "direct":
                    existing.relationship_type = relationship

        # 1. Directly managed Pages via GET /me/accounts
        direct_failed = False
        try:
            for row in self._edge(
                "me/accounts",
                "id,name,category,link,tasks,access_token,picture.type(large)",
                user_access_token,
            ):
                _merge_page(row, relationship="direct")
        except PublisherError as exc:
            if exc.error_category == "expired_credentials":
                raise
            direct_failed = True
            warnings.append(
                f"Could not list directly managed Facebook Pages (/me/accounts): {exc}"
            )

        # 2. Authorized Meta Business Portfolios via GET /me/businesses + owned_pages + client_pages
        if include_business_pages:
            try:
                for biz in self._edge("me/businesses", "id,name", user_access_token):
                    biz_id = str(biz.get("id") or "").strip()
                    if not FB_ID_RE.fullmatch(biz_id):
                        continue
                    businesses_by_id[biz_id] = DiscoveredBusiness(
                        external_business_id=biz_id,
                        name=str(biz.get("name") or biz_id).strip(),
                    )
            except PublisherError as exc:
                if exc.error_category == "expired_credentials":
                    raise
                warnings.append(
                    "Could not list Meta Business Portfolios (/me/businesses). Ensure "
                    "business_management is granted and portfolios are selected during OAuth."
                )

            for biz_id, biz in businesses_by_id.items():
                for edge, rel in (("owned_pages", "owned_page"), ("client_pages", "client_page")):
                    try:
                        try:
                            rows = list(
                                self._edge(
                                    f"{biz_id}/{edge}",
                                    "id,name,category,link,tasks,access_token,picture.type(large)",
                                    user_access_token,
                                )
                            )
                        except PublisherError as field_exc:
                            if field_exc.http_status in (400, 403):
                                rows = list(
                                    self._edge(f"{biz_id}/{edge}", "id,name", user_access_token)
                                )
                            else:
                                raise
                        for row in rows:
                            _merge_page(row, relationship=rel, business_ext_id=biz_id)
                    except PublisherError:
                        edge_label = edge.replace("_", " ")
                        warnings.append(
                            f"Could not load all {edge_label} for business '{biz.name}'."
                        )

        if not pages_by_id and direct_failed:
            raise PublisherError(
                "Facebook returned no Pages. Check granted Page permissions and reauthorize.",
                error_category="missing_permissions",
                code="FB_PAGES_UNAVAILABLE",
            )

        # 3. Verify publishing permissions and Page Access Tokens per discovered Page
        has_publish_scopes = (
            "pages_manage_posts" in granted and "pages_read_engagement" in granted
        )
        for page in pages_by_id.values():
            if not page.page_access_token:
                page.page_access_token = self._fetch_direct_page_token(
                    page.external_account_id, user_access_token
                )
            task_allows_publish = (not page.tasks) or bool(set(page.tasks) & PUBLISH_TASKS)
            if page.page_access_token and has_publish_scopes and task_allows_publish:
                page.publishing_permitted = True
                page.status = "publishing_permitted"
                page.error_message = None
            elif page.page_access_token and not has_publish_scopes:
                page.publishing_permitted = False
                page.status = "missing_permissions"
                page.error_message = (
                    "Missing Meta publish permissions: "
                    + ", ".join(
                        s
                        for s in ("pages_manage_posts", "pages_read_engagement")
                        if s not in granted
                    )
                )
            elif page.page_access_token and not task_allows_publish:
                page.publishing_permitted = False
                page.status = "missing_permissions"
                page.error_message = (
                    "Connected user lacks CREATE_CONTENT/MANAGE task on this Page in "
                    "Meta Business Suite."
                )
            else:
                page.publishing_permitted = False
                page.status = "discovered"
                page.error_message = (
                    "Page discovered via Business Portfolio, but Meta did not issue a Page Access "
                    "Token. Assign Full Control / Content access to this user and reauthorize."
                )

        return (
            list(businesses_by_id.values()),
            list(pages_by_id.values()),
            granted,
            missing,
            warnings,
            expires_at,
        )

    def exchange_oauth_code(
        self,
        *,
        app_id: str,
        app_secret: str,
        code: str,
        redirect_uri: str,
        include_business_pages: bool = True,
    ) -> OAuthExchangeDiscoveryResult:
        clean_app_id = app_id.strip()
        clean_app_secret = app_secret.strip()
        if not clean_app_id or not clean_app_secret:
            raise PublisherError(
                "Meta App ID and App Secret are required to exchange the OAuth code.",
                error_category="invalid_credentials",
                code="FB_APP_CREDENTIALS_MISSING",
            )
        token_resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/oauth/access_token",
            params={
                "client_id": clean_app_id,
                "client_secret": clean_app_secret,
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )
        if token_resp.status_code != 200:
            raise classify_http_failure(token_resp)
        short_token = str((token_resp.json() or {}).get("access_token") or "").strip()
        if not short_token:
            raise PublisherError(
                "Meta OAuth exchange returned an empty access token.",
                error_category="invalid_credentials",
                code="FB_EMPTY_TOKEN",
            )

        user_token = short_token
        expires_at: datetime | None = utc_now_naive() + timedelta(hours=2)
        long_resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": clean_app_id,
                "client_secret": clean_app_secret,
                "fb_exchange_token": short_token,
            },
        )
        if long_resp.status_code == 200 and long_resp.content:
            lj = long_resp.json() or {}
            if lj.get("access_token"):
                user_token = str(lj["access_token"]).strip()
            exp_sec = int(lj.get("expires_in") or 5184000)
            expires_at = utc_now_naive() + timedelta(seconds=exp_sec)

        user = self._fetch_me(user_token)
        businesses, accounts, granted, missing, warnings, debug_exp = self.discover_assets(
            user_access_token=user_token,
            app_id=clean_app_id,
            app_secret=clean_app_secret,
            include_business_pages=include_business_pages,
        )
        return OAuthExchangeDiscoveryResult(
            user=user,
            user_access_token=user_token,
            user_refresh_token=user_token,
            token_expires_at=debug_exp or expires_at,
            granted_permissions=granted,
            missing_permissions=missing,
            businesses=businesses,
            accounts=accounts,
            warnings=warnings,
            api_version=self.api_version,
        )

    def test_connection(
        self,
        *,
        user_access_token: str,
        app_id: str | None = None,
        app_secret: str | None = None,
        include_business_pages: bool = True,
    ) -> OAuthConnectionTestResult:
        try:
            user = self._fetch_me(user_access_token)
            granted, missing, expires_at, is_valid = self._fetch_permissions_and_expiry(
                user_token=user_access_token,
                app_id=app_id,
                app_secret=app_secret,
                include_business_pages=include_business_pages,
            )
            if not is_valid:
                return OAuthConnectionTestResult(
                    valid=False,
                    status="reauthorization_required",
                    user=user,
                    granted_permissions=granted,
                    missing_permissions=missing,
                    token_expires_at=expires_at,
                    error_code="FB_TOKEN_INVALID",
                    error_message="Facebook OAuth token is expired or revoked. Reconnect Account.",
                )
            if any(req in missing for req in REQUIRED_PAGE_PUBLISH_SCOPES):
                return OAuthConnectionTestResult(
                    valid=True,
                    status="missing_permissions",
                    user=user,
                    granted_permissions=granted,
                    missing_permissions=missing,
                    token_expires_at=expires_at,
                    error_code="FB_MISSING_PERMISSIONS",
                    error_message="Missing permissions: " + ", ".join(missing),
                )
            return OAuthConnectionTestResult(
                valid=True,
                status="connected",
                user=user,
                granted_permissions=granted,
                missing_permissions=missing,
                token_expires_at=expires_at,
            )
        except PublisherError as exc:
            status = (
                "reauthorization_required"
                if exc.error_category in {"expired_credentials", "invalid_credentials"}
                else "error"
            )
            return OAuthConnectionTestResult(
                valid=False,
                status=status,
                error_code=exc.code,
                error_message=str(exc)[:500],
            )
