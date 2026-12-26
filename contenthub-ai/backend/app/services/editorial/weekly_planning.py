"""Reserve social slots without network I/O. One transaction owns slots and queue jobs."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.social_identity import account_key, normalize_social_platform_key, provider_limits
from app.models.base import ensure_utc, utc_now_naive
from app.models.medium import MediumReservation as Slot
from app.repositories.weekly_repo import WeeklyRepository
from app.schemas.editorial import WeeklySocialApproval
from app.services.automation import ACTIVE, AutomationService
from app.services.medium_scheduling import cadence_slots, cadence_window
from app.services.mediums import _bounds

KINDS = ("backlink_post", "random_post")


def eligible(medium: Any, profiles: list, connections: dict, sites: set[int]):
    seen = set()
    for profile, platform in profiles:
        conn = connections.get(profile.id)
        if (
            profile.website_id not in sites
            or profile.medium_id != medium.id
            or not profile.is_active
            or not profile.generation_enabled
            or not platform.is_enabled
            or normalize_social_platform_key(platform.platform_key)
            != normalize_social_platform_key(medium.platform_key)
        ):
            continue
        if profile.publishing_method == "api" and (
            getattr(conn, "connection_status", profile.credential_status)
            not in {"configured", "connected", "expiring_soon"}
        ):
            continue
        key = account_key(medium.platform_key, profile, conn)
        if (profile.website_id, key) in seen:
            continue
        seen.add((profile.website_id, key))
        yield profile, key


def missing(medium: Any, kind: str, start: datetime, end: datetime, rows: list):
    count = getattr(medium, f"{kind}_count")
    frequency = getattr(medium, f"{kind}_frequency")
    if count is None or not frequency:
        for unit, period in (("day", "daily"), ("week", "weekly"), ("month", "monthly")):
            value = getattr(medium, f"{kind}s_per_{unit}")
            if value is not None:
                count, frequency = value, period
                break
        else:
            return []
    return cadence_slots(
        count, frequency, start, end, rows, kind, limit=min(count, 1440) * ((end - start).days + 2)
    )


def distribute_account_slots(
    assigned_profiles: list[Any],
    slots: list[tuple[datetime, int]],
    prior_site_counts: dict[int, int] | None = None,
) -> list[tuple[datetime, int, Any]]:
    """Balanced round-robin allocation of a unique publishing account's slots across websites."""
    if not assigned_profiles or not slots:
        return []
    ordered_profiles = sorted(assigned_profiles, key=lambda p: (p.website_id, p.id))
    counts: dict[int, int] = {
        p.website_id: int((prior_site_counts or {}).get(p.website_id, 0))
        for p in ordered_profiles
    }
    allocated: list[tuple[datetime, int, Any]] = []
    for day, offset in slots:
        chosen = min(ordered_profiles, key=lambda p: (counts[p.website_id], p.website_id, p.id))
        counts[chosen.website_id] += 1
        allocated.append((day, offset, chosen))
    return allocated


def provider_time(
    instant: datetime,
    day: datetime,
    end: datetime,
    existing: list[datetime],
    daily: int | None,
    interval: int,
) -> datetime | None:
    first, last = _bounds(day.date())[:2]
    if daily is not None and sum(first <= t < last for t in existing) >= daily:
        return None
    for other in sorted(existing):
        gap = timedelta(minutes=max(1, interval))
        if abs(other - instant) < gap:
            instant = other + gap
    return instant if instant < last and instant <= end else None


def enqueue(queue, rule, slots: list[Slot], actor: str):
    first = slots[0]
    ids = [row.id for row in slots]
    stage = "generate" if first.generation_approved_at else "prepare"
    params = dict(
        weekly_plan_id=first.weekly_plan_id,
        medium_id=first.medium_id,
        website_id=first.website_id,
        social_account_id=first.social_profile_id,
        content_type=first.post_type,
        planned_post_ids=ids,
        stage=stage,
        batch_key=f"social:{stage}:{first.weekly_plan_id}:{ids}",
    )
    job = queue.weekly_batch(rule, first.website_id, params, actor)
    for row in slots:
        row.generation_job_id = job.id
        row.generation_state = "queued"
        row.generation_error = None
    return job


class WeeklyPlanning:
    def __init__(self, editorial):
        self.editorial = editorial
        self.db = editorial._session()
        self.repo = WeeklyRepository(self.db)
        self.mediums = editorial._mediums()
        self.queue = AutomationService(editorial.settings, self.db)

    def prepare(self, start: datetime, end: datetime, website_id: int | None, user_id: int | None):
        # Match MySQL DATETIME precision, including Sunday 23:59:59.999 from the calendar.
        start, end = start.replace(microsecond=0), end.replace(microsecond=0)
        begin = max(start, utc_now_naive())
        if begin >= end or end - start > timedelta(days=93):
            raise ValidationAppError("Choose an upcoming planning window of up to 93 days.")
        rule = self.queue._manual_rule("weekly_plan", False)
        sites = set(self.mediums.repo.active_website_ids())
        if website_id:
            sites.intersection_update({website_id})
        if not sites:
            raise ValidationAppError("Select an active website.")
        plan = self.repo.plan(start, end, website_id or 0)
        actor = f"admin:{user_id}" if user_id else "system"
        occupied = self.editorial.planner_occupied_times(start, end)
        skipped = []
        groups = defaultdict(list)
        counts = dict.fromkeys(KINDS, 0)
        jobs = []
        editorial = False
        settings = {}
        lo = min(cadence_window(begin, end, p)[0] for p in ("monthly", "weekly"))
        hi = max(cadence_window(begin, end, p)[1] for p in ("monthly", "weekly"))
        mediums = self.mediums.repo.mediums(
            category=None, website_id=None, search=None, include_archived=False, is_active=True
        )
        for candidate, candidate_platform in sorted(mediums, key=lambda pair: pair[0].id):
            if candidate_platform.category == "manual":
                continue
            medium, platform = self.mediums._medium(candidate.id, lock=True)
            if not platform.is_active or not medium.is_active or medium.is_archived:
                continue
            # Planning needs configuration only. Avoid loading every historical publication.
            m = self.mediums._response(medium, platform, active_site_ids=list(sites))
            if m.category == "editorial":
                editorial |= any(self.editorial.medium_plan_slots(m, k, start, end) for k in KINDS)
                continue
            if m.category != "social":
                continue
            profiles = self.mediums.repo.social_profiles(m.id)
            connections = self.repo.connections(m.id)
            targets = list(eligible(m, profiles, connections, sites))
            if not targets:
                continue
            keys = self.repo.keys(m.id)
            prior = self.repo.capacity(m.id, lo, hi)
            physical = {
                p.id: account_key(m.platform_key, p, connections.get(p.id)) for p, _ in profiles
            }
            pub_account_ids = {
                p.id: getattr(p, "publishing_account_id", None) for p, _ in profiles
            }
            account_times = defaultdict(list)
            for r in prior:
                r_key = physical.get(r.social_profile_id)
                if r_key is None and getattr(r, "publishing_account_id", None):
                    for pid, paid in pub_account_ids.items():
                        if paid == r.publishing_account_id:
                            r_key = physical.get(pid)
                            break
                account_times[r_key].append(r.published_at or r.scheduled_at)

            # Group eligible website profiles by unique physical publishing account so posting
            # limits apply ONCE per unique account (never multiplied by website assignments).
            accounts_by_key: dict[str, list[Any]] = defaultdict(list)
            for profile, key in targets:
                accounts_by_key[key].append(profile)

            candidates = []
            for key in sorted(accounts_by_key):
                acct_profiles = sorted(accounts_by_key[key], key=lambda p: (p.website_id, p.id))
                acct_pub_ids = {
                    pub_account_ids[p.id] for p in acct_profiles if pub_account_ids.get(p.id)
                }
                # Count ALL prior reservations for this unique publishing account across websites.
                account_rows = [
                    (r.post_type, r.status, r.published_at or r.scheduled_at, r.website_id)
                    for r in prior
                    if (
                        (
                            getattr(r, "publishing_account_id", None) is not None
                            and r.publishing_account_id in acct_pub_ids
                        )
                        or physical.get(r.social_profile_id) == key
                    )
                ]
                peers = [p for p, _ in profiles if physical[p.id] == key and p.is_active]
                daily, interval = provider_limits(peers)

                for kind in KINDS:
                    needed_slots = missing(m, kind, begin, end, account_rows)
                    prior_site_counts: dict[int, int] = defaultdict(int)
                    for r_kind, r_status, _r_at, r_site in account_rows:
                        if r_kind == kind and r_status in {"planned", "reserved", "published"}:
                            prior_site_counts[r_site] += 1
                    distributed = distribute_account_slots(
                        acct_profiles, needed_slots, prior_site_counts
                    )
                    for day, offset, profile in distributed:
                        site = profile.website_id
                        if site not in settings:
                            settings[site] = self.editorial._settings_dict(site)
                        allocation = self.mediums.repo.assignment(m.id, site)
                        candidates.append(
                            (
                                day,
                                offset,
                                kind,
                                profile,
                                key,
                                daily,
                                interval,
                                account_rows,
                                allocation,
                            )
                        )
            # Task-first / day-ordered allocation across unique publishing accounts.
            candidates.sort(key=lambda entry: (KINDS.index(entry[2]), entry[0], entry[1], entry[4]))
            for day, offset, kind, profile, key, daily, interval, rows, allocation in candidates:
                site = profile.website_id
                instant = self.editorial._slot_utc_for_day(
                    day, settings[site], offset, begin, end, occupied
                )
                if instant:
                    instant = provider_time(instant, day, end, account_times[key], daily, interval)
                if not instant:
                    skipped.append(f"{profile.profile_name} has no eligible time on {day.date()}.")
                    continue
                try:
                    # Enforce Medium limit per unique publishing account (site=None sums all
                    # websites sharing this unique account) plus any site-specific allocation cap.
                    self.mediums._ensure_quota_available(
                        medium=medium,
                        platform_category="editorial",
                        allocation=allocation,
                        website_id=site,
                        post_type=kind,
                        day=day.date(),
                        rows=rows,
                    )
                except ConflictError as exc:
                    skipped.append(f"{profile.profile_name} · {exc.detail}")
                    continue
                # Stable even across overlapping week requests and legacy reservations.
                while True:
                    raw = f"weekly:{m.id}:{key}:{site}:{kind}:{day.date()}:{offset}"
                    slot_key = "weekly_social:" + hashlib.sha256(raw.encode()).hexdigest()
                    if slot_key not in keys:
                        break
                    offset += 1
                keys.add(slot_key)
                slot = Slot(
                    weekly_plan_id=plan.id,
                    medium_id=m.id,
                    website_id=site,
                    social_profile_id=profile.id,
                    publishing_account_id=getattr(profile, "publishing_account_id", None),
                    account_key=key,
                    post_type=kind,
                    scheduled_at=instant,
                    idempotency_key=slot_key,
                    status="planned",
                    generation_state="queued",
                )
                self.repo.add(slot)
                groups[KINDS.index(kind), key, site, m.id, profile.id].append(slot)
                counts[kind] += 1
                rows.append((kind, "planned", instant, site))
                occupied.add(instant)
                account_times[key].append(instant)
        self.db.flush()
        size = self.editorial.settings.weekly_social_batch_size
        for group in sorted(groups):
            batch = groups[group]
            for i in range(0, len(batch), size):
                jobs.append(enqueue(self.queue, rule, batch[i : i + size], actor).id)
        if editorial:
            previous = self.queue.repo.job(plan.editorial_job_id) if plan.editorial_job_id else None
            if not previous or previous.status not in ACTIVE:
                params = dict(
                    weekly_plan_id=plan.id,
                    content_type="editorial",
                    user_id=user_id,
                    batch_key=f"editorial:{plan.id}",
                    starts_at=ensure_utc(start).isoformat(),
                    ends_at=ensure_utc(end).isoformat(),
                )
                plan.editorial_job_id = self.queue.weekly_batch(rule, website_id, params, actor).id
                jobs.append(plan.editorial_job_id)
        self.db.commit()
        return dict(
            starts_at=ensure_utc(start),
            ends_at=ensure_utc(end),
            weekly_plan_id=plan.id,
            job_ids=jobs,
            websites_processed=len(sites),
            social_backlink_created=counts[KINDS[0]],
            social_random_created=counts[KINDS[1]],
            total_created=sum(counts.values()),
            skipped_reasons=list(dict.fromkeys(skipped))[:50],
        )

    def approve(self, selections: list[WeeklySocialApproval], user_id: int) -> dict[str, Any]:
        """Approve only the exact proposals shown to the administrator."""
        rule = self.queue._manual_rule("weekly_plan", False)
        expected = {choice.slot_id: choice.job_id for choice in selections}
        rows = self.repo.slots(list(expected), lock=True)
        now = utc_now_naive()
        if (
            not rows
            or len(rows) != len(selections)
            or any(
                row.status != "planned"
                or row.social_post_id
                or row.generation_state != "awaiting_approval"
                or row.generation_job_id != expected[row.id]
                or not row.social_proposal
                or row.generation_approved_at
                for row in rows
            )
        ):
            raise ConflictError("The social plan has changed. Refresh and review it again.")
        if any(row.scheduled_at <= now for row in rows):
            raise ConflictError("A planned posting time has passed. Choose a future post.")

        groups = defaultdict(list)
        for row in rows:
            row.generation_approved_at = now
            key = (
                row.weekly_plan_id,
                row.website_id,
                row.medium_id,
                row.social_profile_id,
                row.post_type,
            )
            groups[key].append(row)
        jobs = []
        size = self.editorial.settings.weekly_social_batch_size
        for batch in groups.values():
            for i in range(0, len(batch), size):
                jobs.append(enqueue(self.queue, rule, batch[i : i + size], f"admin:{user_id}").id)
        self.db.commit()
        return {"approved": len(rows), "job_ids": jobs}

    def retry(self, slot_id: int, user_id: int):
        rule = self.queue._manual_rule("weekly_plan", False)
        rows = self.repo.slots([slot_id], lock=True)
        if not rows:
            raise NotFoundError("Weekly slot not found.")
        row = rows[0]
        job = self.queue.repo.job(row.generation_job_id)
        if (
            row.social_post_id
            or row.status != "planned"
            or row.generation_state == "awaiting_approval"
            or (job and job.status in ACTIVE)
        ):
            raise ConflictError("Only an unfinished, inactive generation can be retried.")
        if row.scheduled_at <= utc_now_naive():
            raise ConflictError("Choose a future posting date before retrying.")
        job = enqueue(self.queue, rule, rows, f"admin:{user_id}")
        self.db.commit()
        return {"job_id": job.id}

    def progress(self, start: datetime, end: datetime, website_id: int | None):
        start, end = start.replace(microsecond=0), end.replace(microsecond=0)
        items = []
        for slot, profile, job, post in self.repo.current(start, end, website_id):
            if post and post.status == "archived":
                continue
            status = slot.generation_state
            if post:
                status = (
                    "pending_review"
                    if post.status in {"pending_review", "needs_review"}
                    else "completed"
                )
            elif status == "awaiting_approval" and slot.social_proposal:
                if slot.scheduled_at <= utc_now_naive():
                    status = "expired"
            elif job and job.status in ACTIVE:
                status = {"running": "generating", "pending": "deferred"}.get(
                    job.status, job.status
                )
            elif job and job.status == "cancelled":
                status = "cancelled"
            elif status != "awaiting_source_update":
                status = "failed"
            proposal = slot.social_proposal or {}
            items.append(
                dict(
                    id=slot.id,
                    weekly_plan_id=slot.weekly_plan_id,
                    medium_id=slot.medium_id,
                    website_id=slot.website_id,
                    social_account_id=slot.social_profile_id,
                    account_name=profile.profile_name,
                    account_url=profile.profile_url,
                    external_account_id=profile.external_account_id,
                    content_type=slot.post_type,
                    proposal_title=proposal.get("title"),
                    proposal_summary=proposal.get("summary"),
                    proposal_keyword=proposal.get("keyword"),
                    target_url=proposal.get("url"),
                    approved_for_generation=slot.generation_approved_at is not None,
                    scheduled_at=ensure_utc(
                        (post.scheduled_for if post else None) or slot.scheduled_at
                    ),
                    social_post_id=slot.social_post_id,
                    status=status,
                    approval_status=post.status if post else None,
                    publishing_status=post.publishing_status if post else None,
                    job_id=slot.generation_job_id,
                    error=slot.generation_error
                    or (job.error if job and not post and status != "awaiting_approval" else None),
                )
            )
        editorial = self.repo.editorial_jobs(start, end, website_id or 0)
        return dict(items=items, editorial_status=editorial[0].status if editorial else None)
