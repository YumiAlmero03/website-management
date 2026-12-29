import { DateTime } from 'luxon'
import type { SocialPostItem, Website } from '~/types/api'
import type { ManualPostingTask, Medium, MediumCategory, MediumPostType } from '~/types/mediums'

export const PLANNER_TIMEZONE = 'Asia/Manila'

export const WEEKDAY_COLUMNS = [
  { dayIndex: 0, shortLabel: 'M', fullLabel: 'Monday' },
  { dayIndex: 1, shortLabel: 'T', fullLabel: 'Tuesday' },
  { dayIndex: 2, shortLabel: 'W', fullLabel: 'Wednesday' },
  { dayIndex: 3, shortLabel: 'Thu', fullLabel: 'Thursday' },
  { dayIndex: 4, shortLabel: 'F', fullLabel: 'Friday' },
  { dayIndex: 5, shortLabel: 'Sat', fullLabel: 'Saturday' },
  { dayIndex: 6, shortLabel: 'Sun', fullLabel: 'Sunday' },
] as const

export type PlannerStatusBucket = 'pending_review' | 'approved' | 'scheduled' | 'published' | 'failed'
export type PlannerContentType = 'backlink' | 'random'

export interface PlannerEditorialTopic {
  id: number
  website_id?: number
  title: string
  focus_keyphrase: string
  secondary_keywords_json: string[]
  content_category: string | null
  status: string
  target_publish_at: string | null
  target_url: string | null
  article_type: string
  medium_id: number | null
  post_type: MediumPostType | null
  target_content_id: number | null
  content_source_id: number | null
  backlink_tier?: string | null
}

export interface PlannerArticleSummary {
  id: number
  website_id: number
  topic_id: number
  status: string
  title: string
}

export interface WeekDaySlot {
  dateKey: string
  shortLabel: string
  fullLabel: string
  displayDate: string
  isToday: boolean
}

export interface WeeklyPlannerBounds {
  monday: DateTime
  sunday: DateTime
  startUtcIso: string
  endUtcIso: string
  dateRangeLabel: string
  days: WeekDaySlot[]
}

export interface WeeklyPlannerCard {
  slot?: WeeklySlot
  approvedForGeneration?: boolean
  uid: string
  sourceKind: 'editorial_topic' | 'social_post' | 'manual_task'
  sourceId: number
  articleId: number | null
  websiteId: number
  websiteName: string
  mediumId: number | null
  category: MediumCategory
  categoryLabel: 'Editorial' | 'Social' | 'Manual'
  platformName: string
  platformKey: string | null
  accountName: string
  accountIdentifier: string | null
  accountUrl: string | null
  contentType: PlannerContentType
  contentTypeLabel: 'Backlink' | 'Random'
  targetWebsiteName: string | null
  backlinkTier: string | null
  title: string
  targetUrl: string | null
  scheduledAtIso: string | null
  dateKey: string | null
  timeLabel: string
  rawStatus: string
  statusBucket: PlannerStatusBucket
  statusLabel: string
  approvable: boolean
  manualTask?: ManualPostingTask
  socialPost?: SocialPostItem
  topic?: PlannerEditorialTopic
}

export interface PlannerStatusCounts {
  pending_review: number
  approved: number
  scheduled: number
  published: number
  failed: number
}

const CATEGORY_LABELS: Record<MediumCategory, 'Editorial' | 'Social' | 'Manual'> = {
  editorial: 'Editorial',
  social: 'Social',
  manual: 'Manual',
}

/**
 * Compute Monday-to-Sunday bounds and day columns in Asia/Manila for the requested week offset.
 */
export function getWeekBounds(anchor?: DateTime | string, weekOffset = 0): WeeklyPlannerBounds {
  const nowManila = DateTime.now().setZone(PLANNER_TIMEZONE)
  const base = typeof anchor === 'string'
    ? DateTime.fromISO(anchor, { zone: PLANNER_TIMEZONE })
    : (anchor ?? nowManila).setZone(PLANNER_TIMEZONE)

  const resolvedBase = base.isValid ? base : nowManila
  const monday = resolvedBase.startOf('week').plus({ weeks: weekOffset }).startOf('day')
  const sunday = monday.plus({ days: 6 }).endOf('day')
  const todayKey = nowManila.toISODate()

  const days: WeekDaySlot[] = WEEKDAY_COLUMNS.map((col) => {
    const dt = monday.plus({ days: col.dayIndex })
    const dateKey = dt.toISODate() ?? monday.toFormat('yyyy-MM-dd')
    return {
      dateKey,
      shortLabel: col.shortLabel,
      fullLabel: col.fullLabel,
      displayDate: dt.toFormat('MMM d'),
      isToday: dateKey === todayKey,
    }
  })

  const sameMonth = monday.month === sunday.month && monday.year === sunday.year
  const dateRangeLabel = sameMonth
    ? `${monday.toFormat('MMM d')} – ${sunday.toFormat('d, yyyy')}`
    : `${monday.toFormat('MMM d')} – ${sunday.toFormat('MMM d, yyyy')}`

  return {
    monday,
    sunday,
    startUtcIso: monday.toUTC().toISO() ?? '',
    endUtcIso: sunday.toUTC().toISO() ?? '',
    dateRangeLabel,
    days,
  }
}

export function formatCardTimeManila(iso: string | null): string {
  if (!iso) return 'Unscheduled'
  const dt = DateTime.fromISO(iso, { zone: 'utc' }).setZone(PLANNER_TIMEZONE)
  if (!dt.isValid) return 'Unscheduled'
  return dt.toFormat('h:mm a')
}

export function toManilaDateKey(iso: string | null): string | null {
  if (!iso) return null
  const dt = DateTime.fromISO(iso, { zone: 'utc' }).setZone(PLANNER_TIMEZONE)
  if (!dt.isValid) return null
  return dt.toISODate()
}

function normalizeHostname(raw: string | null | undefined): string | null {
  if (!raw) return null
  const trimmed = raw.trim().toLowerCase()
  if (!trimmed) return null
  try {
    const withScheme = trimmed.includes('://') ? trimmed : `https://${trimmed}`
    return new URL(withScheme).hostname.replace(/^www\./, '')
  }
  catch {
    return trimmed.replace(/^www\./, '')
  }
}

export function resolveTargetWebsiteName(
  targetUrl: string | null | undefined,
  websites: Pick<Website, 'id' | 'name' | 'domain'>[],
  fallbackWebsiteName: string,
): string {
  const host = normalizeHostname(targetUrl)
  if (host) {
    const matched = websites.find((site) => {
      const siteHost = normalizeHostname(site.domain)
      return Boolean(siteHost && (host === siteHost || host.endsWith(`.${siteHost}`)))
    })
    if (matched) return matched.name
    return host
  }
  return fallbackWebsiteName
}

export function formatAccountIdentifier(
  url: string | null | undefined,
  externalAccountId?: string | null,
  category?: MediumCategory,
): string | null {
  const rawUrl = (url || '').trim()
  if (rawUrl) {
    try {
      const parsed = new URL(rawUrl.includes('://') ? rawUrl : `https://${rawUrl}`)
      const host = parsed.hostname.replace(/^www\./, '')
      const segments = parsed.pathname.split('/').map(s => s.trim()).filter(Boolean)
      const isSocial = category === 'social'
        || /(facebook|fb|instagram|x|twitter|tiktok|youtube|linkedin|threads|pinterest|reddit|telegram|t)\./i.test(host)
      if (isSocial && segments.length > 0) {
        const first = segments[0]!
        if (!['profile.php', 'pages', 'p', 'share', 'watch'].includes(first.toLowerCase())) {
          const handle = first.startsWith('@') ? first : `@${first}`
          return handle
        }
        if (segments.length > 1 && first.toLowerCase() === 'pages') {
          return `@${segments[1]}`
        }
        const idParam = parsed.searchParams.get('id')
        if (idParam) return `ID: ${idParam}`
      }
      const pathPreview = segments.length > 0 ? `/${segments[0]}` : ''
      return `${host}${pathPreview}`
    }
    catch {
      return rawUrl
    }
  }
  const ext = (externalAccountId || '').trim()
  return ext ? `ID: ${ext}` : null
}

function resolveMediumForCard(
  mediumId: number | null | undefined,
  mediums: Medium[],
  fallbackPlatform?: string | null,
  fallbackAccount?: string | null,
): Medium | undefined {
  if (mediumId) {
    const byId = mediums.find(item => item.id === mediumId)
    if (byId) return byId
  }
  if (fallbackAccount && fallbackPlatform) {
    const plat = fallbackPlatform.toLowerCase()
    const acct = fallbackAccount.toLowerCase()
    return mediums.find(item =>
      item.account_name.toLowerCase() === acct
      && (item.platform_key.toLowerCase() === plat || item.platform_name.toLowerCase() === plat),
    )
  }
  return undefined
}

export function normalizeTopicStatus(status: string): { bucket: PlannerStatusBucket; label: string; approvable: boolean } {
  switch (status) {
    case 'published':
      return { bucket: 'published', label: 'Published', approvable: false }
    case 'scheduled':
      return { bucket: 'scheduled', label: 'Scheduled', approvable: false }
    case 'approved':
      return { bucket: 'approved', label: 'Approved', approvable: false }
    case 'rejected':
      return { bucket: 'failed', label: 'Rejected', approvable: false }
    case 'pending_review':
      return { bucket: 'pending_review', label: 'Pending review', approvable: true }
    case 'awaiting_source_update':
      return { bucket: 'pending_review', label: 'Awaiting Source Update', approvable: false }
    case 'needs_review':
      return { bucket: 'pending_review', label: 'Needs Review', approvable: false }
    case 'needs_update':
      return { bucket: 'pending_review', label: 'Needs update', approvable: false }
    case 'draft':
    case 'in_progress':
    case 'planned':
    case 'idea':
    default:
      return { bucket: 'pending_review', label: status.replaceAll('_', ' '), approvable: true }
  }
}

type PlannedSocialPost = Pick<SocialPostItem, 'scheduled_for' | 'publishing_method'>

export function socialApprovalLabel(post: PlannedSocialPost) {
  if (!post.scheduled_for) return 'Approve post'
  if (post.publishing_method === 'manual') return 'Approve & set reminder'
  return Date.parse(post.scheduled_for) <= Date.now() ? 'Approve & queue now' : 'Approve & schedule'
}

export function socialApprovalResult(post: PlannedSocialPost & Pick<SocialPostItem, 'publishing_status'>) {
  if (post.publishing_status !== 'scheduled') return 'Social post approved'
  return post.publishing_method === 'manual' ? 'Manual posting reminder scheduled' : 'Social post queued for publishing'
}

export function normalizeSocialStatus(post: Pick<SocialPostItem, 'status' | 'publishing_status'>): {
  bucket: PlannerStatusBucket
  label: string
  approvable: boolean
} {
  if (post.status === 'awaiting_source_update' || post.publishing_status === 'awaiting_source_update') {
    return normalizeTopicStatus('awaiting_source_update')
  }
  if (post.status === 'generation_failed' || post.publishing_status === 'failed') {
    return { bucket: 'failed', label: 'Failed', approvable: false }
  }
  if (post.publishing_status === 'verification_required') {
    return { bucket: 'failed', label: 'Verify', approvable: false }
  }
  if (post.publishing_status === 'published' || post.publishing_status === 'manually_published') {
    return { bucket: 'published', label: 'Published', approvable: false }
  }
  if (['scheduled', 'queued', 'deferred', 'publishing', 'manual_reminder'].includes(post.publishing_status)) {
    return { bucket: 'scheduled', label: post.publishing_status === 'publishing' ? 'Publishing' : 'Scheduled', approvable: false }
  }
  if (post.status === 'approved') {
    return { bucket: 'approved', label: 'Approved', approvable: false }
  }
  if (post.status === 'rejected') {
    return { bucket: 'failed', label: 'Rejected', approvable: false }
  }
  return { bucket: 'pending_review', label: 'Pending review', approvable: post.status === 'pending_review' }
}

export function normalizeManualTaskStatus(status: string): { bucket: PlannerStatusBucket; label: string } {
  if (status === 'awaiting_source_update') return normalizeTopicStatus(status)
  if (status === 'completed') return { bucket: 'published', label: 'Completed' }
  if (status === 'cancelled') return { bucket: 'failed', label: 'Cancelled' }
  return { bucket: 'pending_review', label: 'Pending task' }
}

export function mapTopicToPlannerCard(
  topic: PlannerEditorialTopic,
  website: Pick<Website, 'id' | 'name' | 'domain'>,
  websites: Pick<Website, 'id' | 'name' | 'domain'>[],
  mediums: Medium[],
  articleByTopicId: Map<number, PlannerArticleSummary>,
): WeeklyPlannerCard | null {
  if (topic.status === 'archived') return null

  const medium = resolveMediumForCard(topic.medium_id, mediums)
  const category: MediumCategory = medium?.category ?? 'editorial'
  const isBacklink = topic.post_type === 'backlink_post'
    || (topic.post_type === null && Boolean(topic.target_url || topic.target_content_id))
  const contentType: PlannerContentType = isBacklink ? 'backlink' : 'random'
  const linkedArticle = articleByTopicId.get(topic.id)
  const status = topic.status === 'approved' && linkedArticle
    && ['needs_review', 'awaiting_source_update', 'scheduled', 'published'].includes(linkedArticle.status)
    ? linkedArticle.status
    : topic.status
  const statusMeta = normalizeTopicStatus(status)

  return {
    uid: `topic-${topic.id}`,
    sourceKind: 'editorial_topic',
    sourceId: topic.id,
    articleId: linkedArticle?.id ?? null,
    websiteId: topic.website_id ?? website.id,
    websiteName: isBacklink ? website.name : 'Random',
    mediumId: topic.medium_id,
    category,
    categoryLabel: CATEGORY_LABELS[category],
    platformName: medium?.platform_name ?? 'Website Blog',
    platformKey: medium?.platform_key ?? null,
    accountName: medium?.account_name ?? (isBacklink ? `${website.name} Editorial` : 'Random Editorial'),
    accountIdentifier: formatAccountIdentifier(medium?.profile_url, null, category),
    accountUrl: medium?.profile_url ?? null,
    contentType,
    contentTypeLabel: isBacklink ? 'Backlink' : 'Random',
    targetWebsiteName: isBacklink ? resolveTargetWebsiteName(topic.target_url, websites, website.name) : null,
    backlinkTier: isBacklink ? (topic.backlink_tier ?? null) : null,
    title: topic.title,
    targetUrl: topic.target_url,
    scheduledAtIso: topic.target_publish_at,
    dateKey: toManilaDateKey(topic.target_publish_at),
    timeLabel: formatCardTimeManila(topic.target_publish_at),
    rawStatus: status,
    statusBucket: statusMeta.bucket,
    statusLabel: statusMeta.label,
    approvable: statusMeta.approvable,
    topic,
  }
}

export function mapSocialPostToPlannerCard(
  post: SocialPostItem,
  websites: Pick<Website, 'id' | 'name' | 'domain'>[],
  mediums: Medium[],
): WeeklyPlannerCard | null {
  if (post.status === 'archived') return null

  const siteName = post.website_name
    ?? websites.find(site => site.id === post.website_id)?.name
    ?? `Website #${post.website_id}`
  const platformName = post.platform_display_name ?? post.platform_key ?? 'Social'
  const accountName = post.social_profile_name ?? `${platformName} Account`
  const matchedMedium = resolveMediumForCard(
    post.medium_id ?? null,
    mediums,
    post.platform_key,
    post.social_profile_name,
  )
  const scheduledAtIso = post.published_at ?? post.scheduled_for ?? post.created_at
  const isBacklink = Boolean(post.website_content_id || post.backlink_target_url || post.target_url_with_utm || post.source_url)
  const targetUrl = post.backlink_target_url ?? post.target_url_with_utm ?? post.source_url
  const statusMeta = normalizeSocialStatus(post)

  return {
    uid: `social-${post.id}`,
    sourceKind: 'social_post',
    sourceId: post.id,
    articleId: null,
    websiteId: post.website_id,
    websiteName: siteName,
    mediumId: matchedMedium?.id ?? post.medium_id ?? null,
    category: 'social',
    categoryLabel: 'Social',
    platformName: matchedMedium?.platform_name ?? platformName,
    platformKey: post.platform_key,
    accountName,
    accountIdentifier: formatAccountIdentifier(
      post.social_profile_url ?? matchedMedium?.profile_url,
      post.social_external_account_id,
      'social',
    ),
    accountUrl: post.social_profile_url ?? matchedMedium?.profile_url ?? null,
    contentType: isBacklink ? 'backlink' : 'random',
    contentTypeLabel: isBacklink ? 'Backlink' : 'Random',
    targetWebsiteName: isBacklink ? resolveTargetWebsiteName(targetUrl, websites, siteName) : null,
    backlinkTier: null,
    title: post.title?.trim() || post.source_title?.trim() || post.caption.slice(0, 72),
    targetUrl,
    scheduledAtIso,
    dateKey: toManilaDateKey(scheduledAtIso),
    timeLabel: formatCardTimeManila(scheduledAtIso),
    rawStatus: post.status === 'awaiting_source_update' ? post.status : post.publishing_status || post.status,
    statusBucket: statusMeta.bucket,
    statusLabel: statusMeta.label,
    approvable: statusMeta.approvable,
    socialPost: post,
  }
}

export function mapManualTaskToPlannerCard(
  task: ManualPostingTask,
  websites: Pick<Website, 'id' | 'name' | 'domain'>[],
  mediums: Medium[],
): WeeklyPlannerCard | null {
  if (task.status === 'cancelled') return null

  const siteName = websites.find(site => site.id === task.website_id)?.name ?? `Website #${task.website_id}`
  const matchedMedium = resolveMediumForCard(task.medium_id, mediums)
  const category: MediumCategory = matchedMedium?.category ?? 'manual'
  const platformName = matchedMedium?.platform_name ?? 'Manual Medium'
  const isBacklink = task.post_type === 'backlink_post'
  const statusMeta = normalizeManualTaskStatus(task.status)

  return {
    uid: `manual-${task.id}`,
    sourceKind: 'manual_task',
    sourceId: task.id,
    articleId: null,
    websiteId: task.website_id,
    websiteName: isBacklink ? siteName : 'Random',
    mediumId: task.medium_id,
    category,
    categoryLabel: CATEGORY_LABELS[category],
    platformName,
    platformKey: matchedMedium?.platform_key ?? null,
    accountName: matchedMedium?.account_name ?? task.account_name,
    accountIdentifier: formatAccountIdentifier(matchedMedium?.profile_url, null, category),
    accountUrl: matchedMedium?.profile_url ?? null,
    contentType: isBacklink ? 'backlink' : 'random',
    contentTypeLabel: isBacklink ? 'Backlink' : 'Random',
    targetWebsiteName: isBacklink ? resolveTargetWebsiteName(task.target_url, websites, siteName) : null,
    backlinkTier: null,
    title: task.caption.trim().slice(0, 80) || `${platformName} manual post`,
    targetUrl: task.target_url,
    scheduledAtIso: task.scheduled_at,
    dateKey: toManilaDateKey(task.scheduled_at),
    timeLabel: formatCardTimeManila(task.scheduled_at),
    rawStatus: task.status,
    statusBucket: statusMeta.bucket,
    statusLabel: statusMeta.label,
    approvable: false,
    manualTask: task,
  }
}

export function groupCardsByDay(cards: WeeklyPlannerCard[], days: WeekDaySlot[]): {
  columns: Array<WeekDaySlot & { cards: WeeklyPlannerCard[] }>
  unscheduled: WeeklyPlannerCard[]
} {
  const byDate = new Map<string, WeeklyPlannerCard[]>()
  for (const day of days) {
    byDate.set(day.dateKey, [])
  }
  const unscheduled: WeeklyPlannerCard[] = []

  const sorted = [...cards].sort((a, b) => {
    const ta = a.scheduledAtIso ? Date.parse(a.scheduledAtIso) : Number.MAX_SAFE_INTEGER
    const tb = b.scheduledAtIso ? Date.parse(b.scheduledAtIso) : Number.MAX_SAFE_INTEGER
    if (ta !== tb) return ta - tb
    return a.uid.localeCompare(b.uid)
  })

  for (const card of sorted) {
    const list = card.dateKey ? byDate.get(card.dateKey) : undefined
    if (list) list.push(card)
    else if (!card.dateKey) unscheduled.push(card)
  }

  return {
    columns: days.map(day => ({
      ...day,
      cards: byDate.get(day.dateKey) ?? [],
    })),
    unscheduled,
  }
}

export interface WeeklySlot {
  id: number
  weekly_plan_id: number
  social_post_id: number | null
  medium_id: number
  website_id: number
  account_name: string
  account_url?: string | null
  external_account_id?: string | null
  scheduled_at: string
  content_type: 'backlink_post' | 'random_post'
  status: string
  proposal_title?: string | null
  proposal_summary?: string | null
  proposal_keyword?: string | null
  target_url?: string | null
  approved_for_generation?: boolean
  approval_status?: string | null
  publishing_status?: string | null
  error: string | null
  job_id: number
}

export function weeklyGenerationCounts(slots: WeeklySlot[]) {
  const generated = slots.filter(s => s.social_post_id !== null).length
  return {
    planned: slots.length,
    awaitingApproval: slots.filter(s => s.status === 'awaiting_approval').length,
    generated,
    queued: slots.filter(s => s.status === 'queued').length,
    failed: slots.filter(s => s.status === 'failed').length,
    deferred: slots.filter(s => s.status === 'deferred').length,
    remaining: slots.filter(s => !s.social_post_id && s.status !== 'cancelled').length,
  }
}

export function slotCard(slot: WeeklySlot, websites: Website[], mediums: Medium[]): WeeklyPlannerCard {
  const site = websites.find(x => x.id === slot.website_id)?.name ?? `Website #${slot.website_id}`
  const medium = mediums.find(x => x.id === slot.medium_id)
  const backlink = slot.content_type === 'backlink_post'
  const review = slot.status === 'awaiting_approval' && !slot.social_post_id
  const preparing = !slot.approved_for_generation && ['queued', 'generating', 'running'].includes(slot.status)
  const publication = slot.social_post_id ? normalizeSocialStatus({
    status: slot.approval_status ?? 'pending_review',
    publishing_status: slot.publishing_status ?? 'unscheduled',
  }) : null
  return {
    uid: `reservation-${slot.id}`, sourceKind: 'social_post', sourceId: slot.social_post_id ?? 0,
    slot, websiteId: slot.website_id, mediumId: slot.medium_id, articleId: null,
    websiteName: site, accountName: slot.account_name,
    accountIdentifier: formatAccountIdentifier(slot.account_url ?? medium?.profile_url, slot.external_account_id, 'social'),
    accountUrl: slot.account_url ?? medium?.profile_url ?? null,
    category: 'social', categoryLabel: 'Social',
    platformName: medium?.platform_name ?? 'Social', platformKey: medium?.platform_key ?? null,
    contentType: backlink ? 'backlink' : 'random', contentTypeLabel: backlink ? 'Backlink' : 'Random',
    targetWebsiteName: backlink ? site : null, targetUrl: slot.target_url ?? null, backlinkTier: null,
    title: slot.proposal_title || slot.error || (slot.social_post_id ? 'Open post' : 'Finding a source'),
    scheduledAtIso: slot.scheduled_at, dateKey: toManilaDateKey(slot.scheduled_at),
    timeLabel: formatCardTimeManila(slot.scheduled_at), rawStatus: slot.status,
    statusBucket: publication?.bucket ?? (['failed', 'cancelled', 'expired'].includes(slot.status)
      ? 'failed' : slot.approved_for_generation ? 'approved' : 'pending_review'),
    statusLabel: publication?.label ?? (review ? 'Awaiting approval' : preparing ? 'Preparing topic' : slot.status.replaceAll('_', ' ')),
    approvable: review && Boolean(slot.job_id),
  }
}

export function isCardRemovable(card: Pick<WeeklyPlannerCard, 'statusBucket' | 'slot'>): boolean {
  return !card.slot && card.statusBucket !== 'published'
}

export function isCardClearable(card: WeeklyPlannerCard): boolean {
  // The card may display a linked draft's review status even after topic approval.
  if (card.topic?.status === 'approved') return false
  if (card.socialPost?.status === 'approved' || card.slot?.approved_for_generation || card.approvedForGeneration) return false
  return isCardRemovable(card) || Boolean(card.slot && !card.slot.social_post_id)
}

export function isCardMovable(card: Pick<WeeklyPlannerCard, 'statusBucket' | 'rawStatus' | 'slot'>): boolean {
  return !card.slot && card.statusBucket !== 'published' && card.rawStatus !== 'publishing'
}

export function moveCardToDateInList(
  cards: WeeklyPlannerCard[],
  uid: string,
  targetDateKey: string,
  scheduledAtIso?: string,
): WeeklyPlannerCard[] {
  return cards.map((card) => {
    if (card.uid !== uid) return card
    const nextIso = scheduledAtIso ?? card.scheduledAtIso
    return {
      ...card,
      dateKey: targetDateKey,
      scheduledAtIso: nextIso,
      timeLabel: scheduledAtIso ? formatCardTimeManila(scheduledAtIso) : card.timeLabel,
    }
  })
}

export function summarizeCardCounts(cards: WeeklyPlannerCard[]): PlannerStatusCounts {
  const counts: PlannerStatusCounts = {
    pending_review: 0,
    approved: 0,
    scheduled: 0,
    published: 0,
    failed: 0,
  }
  for (const card of cards) {
    if (card.slot && !card.slot.social_post_id && !card.approvable && card.statusBucket === 'pending_review') continue
    counts[card.statusBucket] += 1
  }
  return counts
}
