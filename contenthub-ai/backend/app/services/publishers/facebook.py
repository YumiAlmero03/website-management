from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from app.config import Settings
from app.models.base import utc_now_naive
from app.services.publishers.base import (
    AccountVerifyResult,
    BasePublisherAdapter,
    OAuthCallbackResult,
    OAuthStartResult,
    OAuthTokenRefreshResult,
    PublisherCapabilities,
    PublishRequest,
    PublishResult,
    ReconcileResult,
    TargetResourceOption,
    classify_http_failure,
)
from app.services.publishers.exceptions import PublisherError


class FacebookPagesAdapter(BasePublisherAdapter):
    """Official Meta Graph API (v27.0) adapter for Facebook Pages only."""

    allowed_hosts = frozenset({"graph.facebook.com", "www.facebook.com"})
    capabilities = PublisherCapabilities(
        platform_key="facebook",
        display_name="Facebook",
        priority_tier=1,
        supports_official_api=True,
        supports_manual_fallback=True,
        supports_oauth=True,
        supports_pkce=False,
        supports_refresh=True,
        supports_target_selection=True,
        supports_text_post=True,
        supports_link_post=True,
        supports_image_post=True,
        supports_native_schedule=True,
        supports_reconcile=True,
        requires_media=False,
        requires_external_media_url=False,
        requires_paid_api_ack=False,
        required_scopes=("pages_manage_posts", "pages_read_engagement", "pages_show_list"),
        api_version="v27.0",
        limitations_summary=(
            "Publishing requires a Page access token. To find Pages owned by or shared "
            "with a business portfolio, enable portfolio access in Connect OAuth."
        ),
        rate_limit_summary="Meta Business Use Case Graph API quota; ~25-100 Page posts/day.",
    )

    def validate_credentials(self, credentials: dict[str, str | None]) -> None:
        token = (credentials.get("access_token") or "").strip()
        if not token:
            raise PublisherError(
                "Facebook Page Access Token is required for API publishing.",
                error_category="invalid_credentials",
                code="FB_TOKEN_MISSING",
            )

    def build_oauth_authorize_url(
        self,
        *,
        credentials: dict[str, str | None],
        redirect_uri: str,
        state: str,
        scopes: list[str] | None = None,
    ) -> OAuthStartResult:
        app_id = (credentials.get("app_id") or "").strip()
        if not app_id:
            raise PublisherError(
                "Meta App ID is required before starting Facebook OAuth.",
                error_category="invalid_credentials",
                code="FB_APP_ID_MISSING",
            )
        chosen_scopes = tuple(dict.fromkeys((*self.capabilities.required_scopes, *(scopes or []))))
        params = urlencode(
            {
                "client_id": app_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "response_type": "code",
                "scope": ",".join(chosen_scopes),
                "auth_type": "rerequest",
            }
        )
        return OAuthStartResult(
            authorization_url=f"https://www.facebook.com/{self.api_version}/dialog/oauth?{params}",
            state=state,
            requested_scopes=chosen_scopes,
        )

    def _edge(self, path: str, fields: str, token: str) -> Iterator[dict[str, Any]]:
        """Follow cursors on the original Graph edge, never forward a token to a paging URL."""
        params = {"fields": fields, "limit": "100"}
        seen: set[str] = set()
        while True:
            response = self.http.request(
                "GET", f"https://graph.facebook.com/{self.api_version}/{path}",
                params=params, headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code != 200:
                raise classify_http_failure(response)
            try:
                body = response.json()
            except ValueError:
                body = None
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise PublisherError(
                    "Facebook returned an invalid Page list. Refresh Pages to try again.",
                    error_category="provider_outage", code="FB_INVALID_LIST",
                )
            yield from (row for row in body["data"] if isinstance(row, dict))
            paging = body.get("paging") or {}
            if not isinstance(paging, dict) or not paging.get("next"):
                return
            cursors = paging.get("cursors")
            after = cursors.get("after") if isinstance(cursors, dict) else None
            if not after:
                query = parse_qs(urlsplit(str(paging["next"])).query)
                after = next(iter(query.get("after", [])), None)
            if not isinstance(after, str) or not after or after in seen:
                raise PublisherError(
                    "Facebook could not finish listing Pages. Refresh Pages to try again.",
                    error_category="provider_outage", code="FB_INCOMPLETE_LIST",
                )
            seen.add(after)
            params["after"] = after

    def discover_pages(
        self, user_token: str, *, include_business_pages: bool,
    ) -> tuple[list[TargetResourceOption], dict[str, Any]]:
        """Merge direct, business-owned and shared Pages, keeping tokens out of metadata."""
        pages: dict[str, TargetResourceOption] = {}
        warnings: list[str] = []
        portfolios: dict[str, str] = {}

        def add_page(row: dict[str, Any], portfolio: str | None = None) -> None:
            page_id = str(row.get("id") or "").strip()
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", page_id):
                return
            if page_id not in pages:
                pages[page_id] = TargetResourceOption(
                    target_id=page_id,
                    name=str(row.get("name") or page_id),
                    account_type="facebook_page",
                    profile_url=row.get("link") or f"https://www.facebook.com/{page_id}",
                    access_token_override=row.get("access_token"),
                    metadata={
                        "category": row.get("category"),
                        "tasks": row.get("tasks") or [],
                        "business_portfolios": [],
                    },
                )
            names = pages[page_id].metadata["business_portfolios"]
            if portfolio and portfolio not in names:
                names.append(portfolio)

        direct_failed = False
        try:
            for row in self._edge(
                "me/accounts", "id,name,category,link,tasks,access_token", user_token
            ):
                add_page(row)
        except PublisherError as exc:
            if not include_business_pages or exc.error_category == "expired_credentials":
                raise
            direct_failed = True
            warnings.append("Facebook could not load all directly managed Pages.")

        if include_business_pages:
            try:
                for business in self._edge("me/businesses", "id,name", user_token):
                    business_id = str(business.get("id") or "").strip()
                    if re.fullmatch(r"[a-zA-Z0-9_-]+", business_id):
                        portfolios[business_id] = str(business.get("name") or business_id)
            except PublisherError:
                warnings.append(
                    "Facebook could not list all portfolios. Check business_management in "
                    "your Meta app and reconnect with access to each portfolio."
                )
            if not portfolios and not warnings:
                warnings.append(
                    "Meta returned no portfolios. Check your business access and choose "
                    "the portfolios and Pages when you authorize again."
                )
            for business_id, name in portfolios.items():
                for edge, label in (("owned_pages", "owned"), ("client_pages", "shared")):
                    try:
                        for row in self._edge(f"{business_id}/{edge}", "id,name", user_token):
                            add_page(row, name)
                    except PublisherError:
                        warnings.append(f"Could not load all {label} Pages for {name}.")
        if not pages and direct_failed:
            raise PublisherError(
                "Facebook could not load Pages. Check your Page permissions and reconnect.",
                error_category="missing_permissions", code="FB_PAGES_UNAVAILABLE",
            )
        return list(pages.values()), {
            "include_business_pages": include_business_pages,
            "facebook_portfolios": list(portfolios.values()),
            "facebook_page_warnings": warnings,
        }

    def _direct_page_token(self, page_id: str, user_token: str) -> str | None:
        response = self.http.request(
            "GET", f"https://graph.facebook.com/{self.api_version}/{page_id}",
            params={"fields": "access_token"},
            headers={"Authorization": f"Bearer {user_token}"},
        )
        if response.status_code != 200:
            raise classify_http_failure(response)
        try:
            page = response.json()
        except ValueError:
            return None
        if not isinstance(page, dict) or str(page.get("id") or page_id) != page_id:
            return None
        return str(page.get("access_token") or "").strip() or None

    def _listed_page_token(self, page_id: str, user_token: str) -> str | None:
        for row in self._edge("me/accounts", "id,access_token", user_token):
            if str(row.get("id")) == page_id:
                token = str(row.get("access_token") or "").strip()
                if token and token != user_token:
                    return token
        return None

    def page_token_for_selection(self, page_id: str, user_token: str) -> str:
        """A portfolio listing alone is not evidence that the user may post as this Page."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", page_id):
            raise PublisherError(
                "Select a Facebook Page from the current list.",
                error_category="unsupported_account", code="FB_INVALID_PAGE",
            )
        try:
            token = self._direct_page_token(page_id, user_token)
            if token and token != user_token:
                return token
        except PublisherError as exc:
            if exc.retryable or exc.error_category == "expired_credentials":
                raise
        token = self._listed_page_token(page_id, user_token)
        if token:
            return token
        raise PublisherError(
            "Meta did not issue a Page access token. Check your content access for this Page "
            "in Meta Business Suite and select it when reconnecting with Connect OAuth.",
            error_category="missing_permissions", code="FB_PAGE_TOKEN_UNAVAILABLE",
        )

    def exchange_oauth_code(
        self,
        *,
        credentials: dict[str, str | None],
        code: str,
        redirect_uri: str,
        code_verifier: str | None = None,
        include_business_pages: bool = False,
        previous_page_id: str | None = None,
    ) -> OAuthCallbackResult:
        app_id = (credentials.get("app_id") or "").strip()
        app_secret = (credentials.get("app_secret") or "").strip()
        if not app_id or not app_secret:
            raise PublisherError(
                "Meta App ID and App Secret are required to exchange OAuth code.",
                error_category="invalid_credentials",
                code="FB_APP_CREDENTIALS_MISSING",
            )

        token_resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/oauth/access_token",
            params={
                "client_id": app_id,
                "client_secret": app_secret,
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )
        if token_resp.status_code != 200:
            raise classify_http_failure(token_resp)
        short_token = str(token_resp.json().get("access_token") or "").strip()
        if not short_token:
            raise PublisherError(
                "Meta OAuth exchange returned empty access token.",
                error_category="invalid_credentials",
                code="FB_EMPTY_TOKEN",
            )

        # Exchange for ~60-day long-lived user token, then list Pages (/me/accounts)
        long_resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": app_secret,
                "fb_exchange_token": short_token,
            },
        )
        user_token = short_token
        expires_at = utc_now_naive() + timedelta(hours=2)
        if long_resp.status_code == 200:
            long_json = long_resp.json()
            user_token = str(long_json.get("access_token") or short_token).strip()
            exp_sec = int(long_json.get("expires_in") or 5184000)
            expires_at = utc_now_naive() + timedelta(seconds=exp_sec)

        targets, metadata = self.discover_pages(
            user_token, include_business_pages=include_business_pages,
        )
        # An incomplete or changed list must never switch an existing publishing destination.
        selected = next(
            (page for page in targets if page.target_id == previous_page_id), None
        )
        if not previous_page_id and len(targets) == 1 and not include_business_pages:
            selected = targets[0]
        page_token = selected.access_token_override if selected else None
        if selected and not page_token and previous_page_id:
            try:
                page_token = self._direct_page_token(selected.target_id, user_token)
            except PublisherError:
                metadata["facebook_page_warnings"].append(
                    "Check access to the previously selected Page and confirm your destination."
                )
        if not page_token or page_token == user_token:
            selected = None
        return OAuthCallbackResult(
            access_token=page_token if selected and page_token else user_token,
            refresh_token=user_token,
            token_expires_at=None if selected else expires_at,
            granted_scopes=list(self.capabilities.required_scopes),
            external_account_id=selected.target_id if selected else None,
            external_display_name=selected.name if selected else None,
            profile_url=selected.profile_url if selected else None,
            account_type="facebook_page",
            target_resource_id=selected.target_id if selected else None,
            target_resource_name=selected.name if selected else None,
            available_targets=targets,
            metadata=metadata,
            access_tier="dev_mode_or_approved",
        )

    def refresh_credentials(
        self, *, credentials: dict[str, str | None]
    ) -> OAuthTokenRefreshResult:
        app_id = (credentials.get("app_id") or "").strip()
        app_secret = (credentials.get("app_secret") or "").strip()
        exchange_token = (
            credentials.get("refresh_token") or credentials.get("access_token") or ""
        ).strip()
        if not app_id or not app_secret or not exchange_token:
            raise PublisherError(
                "App ID, App Secret, and an active Meta token are required to refresh.",
                error_category="expired_credentials",
                code="FB_REFRESH_CREDS_MISSING",
            )
        resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": app_secret,
                "fb_exchange_token": exchange_token,
            },
        )
        if resp.status_code != 200:
            raise classify_http_failure(resp)
        payload = resp.json()
        new_token = str(payload.get("access_token") or "").strip()
        if not new_token:
            raise PublisherError(
                "Meta token refresh returned empty token.",
                error_category="expired_credentials",
                code="FB_REFRESH_EMPTY",
            )
        exp_sec = int(payload.get("expires_in") or 5184000)
        return OAuthTokenRefreshResult(
            access_token=new_token,
            refresh_token=new_token,
            token_expires_at=utc_now_naive() + timedelta(seconds=exp_sec),
        )

    def verify_connection(
        self,
        *,
        credentials: dict[str, str | None],
        external_account_id: str | None = None,
        target_resource_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AccountVerifyResult:
        self.validate_credentials(credentials)
        token = (credentials.get("access_token") or "").strip()
        page_id = (target_resource_id or external_account_id or "me").strip()

        page_resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/{page_id}",
            params={
                "fields": "id,name,link,category,fan_count",
                "access_token": token,
            },
        )
        if page_resp.status_code != 200:
            err_body = page_resp.text or ""
            if page_id == "me" and "nonexisting field (category)" in err_body:
                raise PublisherError(
                    "No Facebook Page is selected yet, or the token is a personal User Access "
                    "Token instead of a Facebook Page Access Token. Select a managed Facebook "
                    "Page from the Target dropdown first (or paste a Page Access Token).",
                    error_category="unsupported_account",
                    code="FB_PAGE_SELECTION_REQUIRED",
                )
            raise classify_http_failure(page_resp)
        page_data = page_resp.json()
        resolved_id = str(page_data.get("id") or page_id)
        resolved_name = str(page_data.get("name") or resolved_id)
        profile_url = page_data.get("link") or f"https://www.facebook.com/{resolved_id}"

        # Reject personal profiles explicitly if category absent on /me user node
        is_user_node = "category" not in page_data and page_id == "me"
        if is_user_node:
            raise PublisherError(
                "Token belongs to a personal Facebook user rather than a Facebook Page. "
                "Select a managed Facebook Page or use Manual Publishing.",
                error_category="unsupported_account",
                code="FB_PERSONAL_PROFILE_UNSUPPORTED",
            )

        granted_scopes: list[str] = []
        missing_scopes: list[str] = []
        expires_at: Any = None
        app_id = (credentials.get("app_id") or "").strip()
        app_secret = (credentials.get("app_secret") or "").strip()
        if app_id and app_secret:
            dbg = self.http.request(
                "GET",
                f"https://graph.facebook.com/{self.api_version}/debug_token",
                params={
                    "input_token": token,
                    "access_token": f"{app_id}|{app_secret}",
                },
            )
            if dbg.status_code == 200:
                ddata = (dbg.json() or {}).get("data") or {}
                if not ddata.get("is_valid", True):
                    raise PublisherError(
                        "Facebook Page token failed validation (is_valid=false).",
                        error_category="expired_credentials",
                        code="FB_TOKEN_INVALID",
                    )
                granted_scopes = [str(s) for s in (ddata.get("scopes") or [])]
                missing_scopes = [
                    req
                    for req in ("pages_manage_posts", "pages_read_engagement")
                    if req not in granted_scopes
                ]
                exp_ts = int(ddata.get("expires_at") or 0)
                if exp_ts > 0:
                    expires_at = utc_now_naive()
                    from datetime import UTC, datetime

                    expires_at = datetime.fromtimestamp(exp_ts, tz=UTC).replace(tzinfo=None)

        status_val = "missing_permissions" if missing_scopes else "connected"
        elig_val = "restricted" if missing_scopes else "eligible"
        return AccountVerifyResult(
            connected=not missing_scopes,
            connection_status=status_val,
            eligibility_status=elig_val,
            eligibility_notes=(
                "Missing permissions: " + ", ".join(missing_scopes)
                if missing_scopes
                else (
                    f"Verified Facebook Page '{resolved_name}' "
                    f"({page_data.get('category') or 'Page'})."
                )
            ),
            account_type="facebook_page",
            external_account_id=resolved_id,
            external_display_name=resolved_name,
            profile_url=profile_url,
            target_resource_id=resolved_id,
            target_resource_name=resolved_name,
            granted_scopes=granted_scopes,
            missing_scopes=missing_scopes,
            token_expires_at=expires_at,
            metadata={"category": page_data.get("category")},
        )

    def _resolve_page_token(
        self, *, page_id: str, credentials: dict[str, str | None]
    ) -> str:
        """Resolve a genuine Facebook Page Access Token (never publish with a User token)."""
        token = (credentials.get("access_token") or "").strip()
        refresh_token = (credentials.get("refresh_token") or "").strip()
        candidate_tokens = [token]
        if refresh_token and refresh_token != token:
            candidate_tokens.append(refresh_token)

        # Prefer the Page node for business-owned Pages, then try the paginated list.
        for cand in candidate_tokens:
            try:
                page_token = self._direct_page_token(page_id, cand)
            except PublisherError:
                continue
            if page_token:
                return page_token
        for cand in reversed(candidate_tokens):
            try:
                page_token = self._listed_page_token(page_id, cand)
            except PublisherError:
                continue
            if page_token:
                return page_token

        # Inspect token type so we surface an actionable error instead of Meta's
        #    cryptic deprecated "publish_actions" error when only a User token is present.
        app_id = (credentials.get("app_id") or "").strip()
        app_secret = (credentials.get("app_secret") or "").strip()
        if app_id and app_secret:
            try:
                dbg = self.http.request(
                    "GET",
                    f"https://graph.facebook.com/{self.api_version}/debug_token",
                    params={
                        "input_token": token,
                        "access_token": f"{app_id}|{app_secret}",
                    },
                )
                if dbg.status_code == 200 and dbg.content:
                    ddata = (dbg.json() or {}).get("data") or {}
                    token_type = str(ddata.get("type") or "").upper()
                    if token_type == "USER":
                        scopes = [str(s) for s in (ddata.get("scopes") or [])]
                        missing = [
                            req
                            for req in ("pages_show_list", "pages_manage_posts")
                            if req not in scopes
                        ]
                        if missing:
                            raise PublisherError(
                                "Stored Facebook token is a User token missing required Page "
                                f"scopes ({', '.join(missing)}). Reconnect via Connect OAuth "
                                "and grant access to your Facebook Page.",
                                error_category="missing_permissions",
                                code="FB_PAGE_SCOPES_MISSING",
                            )
                        raise PublisherError(
                            f"Meta did not issue a Page Access Token for Page ID '{page_id}'. "
                            "Ensure your Facebook account has Full Control (or Create Content) "
                            "on this Page in Meta Business Suite. Use Connect OAuth to grant "
                            "access to the portfolio and Page.",
                            error_category="missing_permissions",
                            code="FB_PAGE_TOKEN_UNAVAILABLE",
                        )
            except PublisherError as exc:
                if exc.code in {"FB_PAGE_SCOPES_MISSING", "FB_PAGE_TOKEN_UNAVAILABLE"}:
                    raise
        return token

    def publish_post(self, request: PublishRequest) -> PublishResult:
        self.validate_credentials(request.credentials)
        page_id = (request.target_resource_id or request.external_account_id or "").strip()
        if not page_id:
            raise PublisherError(
                "Facebook Page ID is required before publishing.",
                error_category="unsupported_account",
                code="FB_PAGE_ID_MISSING",
            )
        token = self._resolve_page_token(page_id=page_id, credentials=request.credentials)

        message = request.assembled_content.strip()
        if request.media:
            primary = request.media[0]
            endpoint = f"https://graph.facebook.com/{self.api_version}/{page_id}/photos"
            data = {"caption": message, "access_token": token, "published": "true"}
            files: dict[str, Any] | None = None
            if primary.file_path:
                root = Settings().resolved_storage_root.resolve()
                fpath = (root / primary.file_path).resolve()
                if str(fpath).startswith(str(root)) and fpath.is_file():
                    files = {
                        "source": (
                            Path(primary.file_path).name,
                            fpath.read_bytes(),
                            primary.mime_type or "image/jpeg",
                        )
                    }
            if files is None:
                media_url = primary.public_url or primary.source_url
                if not media_url:
                    raise PublisherError(
                        "Facebook photo post requires a local image or reachable URL.",
                        error_category="invalid_media",
                        code="FB_MEDIA_UNAVAILABLE",
                    )
                data["url"] = media_url
            resp = self.http.request(
                "POST",
                endpoint,
                data=data,
                files=files,
                is_publish_mutation=True,
            )
        else:
            endpoint = f"https://graph.facebook.com/{self.api_version}/{page_id}/feed"
            payload: dict[str, Any] = {
                "message": message,
                "access_token": token,
                "published": True,
            }
            if request.source_url:
                payload["link"] = request.source_url
            resp = self.http.request(
                "POST",
                endpoint,
                json=payload,
                is_publish_mutation=True,
            )

        if resp.status_code not in (200, 201):
            raise classify_http_failure(resp, is_publish_mutation=True)

        res_json = resp.json() if resp.content else {}
        ext_id = str(res_json.get("post_id") or res_json.get("id") or "").strip() or None
        pub_url = self._fetch_permalink(ext_id=ext_id, token=token)
        return PublishResult(
            external_post_id=ext_id,
            published_url=pub_url,
            http_status=resp.status_code,
            verification_status="api_verified",
            response_summary={"id": ext_id, "permalink_url": pub_url},
        )

    def _fetch_permalink(
        self, *, ext_id: str | None, token: str
    ) -> str | None:
        if not ext_id:
            return None
        try:
            resp = self.http.request(
                "GET",
                f"https://graph.facebook.com/{self.api_version}/{ext_id}",
                params={"fields": "permalink_url", "access_token": token},
            )
            if resp.status_code == 200:
                link = resp.json().get("permalink_url")
                if isinstance(link, str) and link.strip():
                    return link.strip()
        except PublisherError:
            pass
        return None

    def reconcile_publication(
        self,
        *,
        request: PublishRequest,
        external_post_id: str | None = None,
    ) -> ReconcileResult:
        token = (request.credentials.get("access_token") or "").strip()
        page_id = (request.target_resource_id or request.external_account_id or "").strip()
        if not token or not page_id:
            return ReconcileResult(
                exists=False, indeterminate=True, note="Missing Page credentials to reconcile."
            )
        if external_post_id:
            resp = self.http.request(
                "GET",
                f"https://graph.facebook.com/{self.api_version}/{external_post_id}",
                params={"fields": "id,permalink_url", "access_token": token},
            )
            if resp.status_code == 200:
                data = resp.json()
                return ReconcileResult(
                    exists=True,
                    external_post_id=str(data.get("id") or external_post_id),
                    published_url=data.get("permalink_url"),
                    note="Confirmed post exists via Graph API.",
                )
        feed_resp = self.http.request(
            "GET",
            f"https://graph.facebook.com/{self.api_version}/{page_id}/published_posts",
            params={"fields": "id,message,permalink_url", "limit": 10, "access_token": token},
        )
        if feed_resp.status_code != 200:
            return ReconcileResult(
                exists=False,
                indeterminate=True,
                note=f"Graph reconciliation HTTP {feed_resp.status_code}.",
            )
        needle = request.caption.strip()[:120]
        for row in feed_resp.json().get("data") or []:
            msg = str(row.get("message") or "")
            if needle and needle in msg:
                return ReconcileResult(
                    exists=True,
                    external_post_id=str(row.get("id") or ""),
                    published_url=row.get("permalink_url"),
                    note="Matched recent Page post after timeout.",
                )
        return ReconcileResult(
            exists=False,
            indeterminate=False,
            note="Not found in recent Facebook Page posts; safe to retry if intended.",
        )


def make_httpx_transport_for_test(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)
