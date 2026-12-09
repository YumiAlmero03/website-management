import type { Medium, MediumCategory, MediumLimits, MediumPostingLimitInput, MediumPostType, MediumPublishedItem, PostingFrequency, PostingPeriodUnit, PublishedSourceKind } from '~/types/mediums'

export const mediumCategories: Record<MediumCategory, string> = {
  editorial: 'Editorial',
  social: 'Social',
  manual: 'Manual',
}

export const mediumPostTypes: Record<MediumPostType, string> = {
  backlink_post: 'Backlink post',
  random_post: 'Random post',
}

export const publishedSourceKindLabels: Record<PublishedSourceKind, string> = {
  article: 'Article',
  social_post: 'Social post',
  manual_task: 'Manual post',
}

export function formatPublishedVerification(
  item: Pick<MediumPublishedItem, 'api_verified' | 'administrator_reported'>,
): { label: string; color: 'success' | 'neutral' } {
  if (item.api_verified) return { label: 'API verified', color: 'success' }
  if (item.administrator_reported) return { label: 'Admin reported', color: 'neutral' }
  return { label: 'Published', color: 'neutral' }
}

export function formatPublishedWebsiteLabel(
  item: Pick<MediumPublishedItem, 'post_type' | 'website_name' | 'website_id'>,
): string {
  if (item.post_type === 'random_post') return 'Random'
  if (item.website_name) return item.website_name
  return item.website_id ? `Website #${item.website_id}` : '—'
}

export const postingPeriodOptions: ReadonlyArray<{ value: PostingPeriodUnit; label: string }> = [
  { value: 'day', label: 'Day' },
  { value: 'month', label: 'Month' },
  { value: 'week', label: 'Week' },
]

export type PostingLimitSelection = Record<PostingPeriodUnit, string>

export const postingFrequencies: { value: PostingFrequency; label: string }[] = [
  { value: 'daily', label: 'Daily' },
  { value: 'weekly', label: 'Weekly' },
  { value: 'monthly', label: 'Monthly' },
]

const frequencyUnits: Record<PostingFrequency, PostingPeriodUnit> = {
  daily: 'day',
  weekly: 'week',
  monthly: 'month',
}

export interface AccountPostingLimitSelection {
  count: string
  frequency: PostingFrequency
  reviewAction: 'keep' | 'replace' | 'clear' | null
}

const PERIOD_UNITS: readonly PostingPeriodUnit[] = ['day', 'week', 'month']

function limitFieldKey(postType: MediumPostType, unit: PostingPeriodUnit): keyof MediumLimits {
  const prefix = postType === 'backlink_post' ? 'backlink' : 'random'
  return `${prefix}_posts_per_${unit}` as keyof MediumLimits
}

export function parsePostingLimit(value: string | number): number | null {
  const text = String(value).trim()
  if (!text) return null
  if (!/^\d+$/.test(text) || Number(text) > 2_147_483_647) {
    throw new Error('Posting limits must be whole numbers between zero and 2,147,483,647.')
  }
  return Number(text)
}

export function formatPostingLimit(value: number | null): string {
  if (value === null) return 'Unset'
  return value === 0 ? 'Off' : String(value)
}

export function readPostingLimitSelection(
  limits: Partial<MediumLimits> | null | undefined,
  postType: MediumPostType,
): PostingLimitSelection {
  const result: PostingLimitSelection = { day: '', week: '', month: '' }
  for (const unit of PERIOD_UNITS) {
    const value = limits?.[limitFieldKey(postType, unit)]
    if (value !== null && value !== undefined) result[unit] = String(value)
  }
  return result
}

export function buildPostingLimitsPayload(
  backlink: PostingLimitSelection,
  random: PostingLimitSelection,
): MediumLimits {
  const payload: MediumLimits = {
    backlink_posts_per_day: null,
    backlink_posts_per_week: null,
    backlink_posts_per_month: null,
    random_posts_per_day: null,
    random_posts_per_week: null,
    random_posts_per_month: null,
  }
  for (const unit of PERIOD_UNITS) {
    payload[limitFieldKey('backlink_post', unit)] = parsePostingLimit(backlink[unit])
    payload[limitFieldKey('random_post', unit)] = parsePostingLimit(random[unit])
  }
  return payload
}

export function readAccountPostingLimit(
  medium: Partial<Medium> | null | undefined,
  postType: MediumPostType,
): AccountPostingLimitSelection {
  if (!medium) return { count: '0', frequency: 'daily', reviewAction: null }
  const count = medium[`${postType}_count`]
  const frequency = medium[`${postType}_frequency`]
  const legacy = postingFrequencies.filter(option =>
    medium[limitFieldKey(postType, frequencyUnits[option.value])] != null,
  )
  if (
    medium[`${postType}_limits_need_review`]
    || (count === undefined && frequency === undefined && legacy.length > 1)
  ) {
    return { count: '', frequency: 'daily', reviewAction: 'keep' }
  }
  if (count === undefined && frequency === undefined && legacy.length === 1) {
    const legacyFrequency = legacy[0]!.value
    const legacyCount = medium[limitFieldKey(postType, frequencyUnits[legacyFrequency])]
    return { count: String(legacyCount), frequency: legacyFrequency, reviewAction: null }
  }
  return { count: String(count ?? ''), frequency: frequency ?? 'daily', reviewAction: null }
}

export function buildAccountPostingLimitPayload(
  selection: Record<MediumPostType, AccountPostingLimitSelection>,
  medium: Partial<Medium> | null | undefined,
): MediumPostingLimitInput {
  const payload: MediumPostingLimitInput = {}
  for (const postType of ['backlink_post', 'random_post'] as const) {
    const current = selection[postType]
    if (current.reviewAction === 'keep') continue
    const count = current.reviewAction === 'clear' ? null : parsePostingLimit(current.count)
    if (current.reviewAction === 'replace' && count === null) {
      throw new Error(`Enter a count to replace the ${mediumPostTypes[postType].toLowerCase()} limits.`)
    }
    const frequency = count === null ? null : current.frequency
    const previous = readAccountPostingLimit(medium, postType)
    if (medium && !current.reviewAction && count === parsePostingLimit(previous.count)
      && (count === null || frequency === previous.frequency)) continue
    payload[`${postType}_count`] = count
    payload[`${postType}_frequency`] = frequency
  }
  return payload
}

export function accountWeeklyTotal(count: string, frequency: PostingFrequency): string {
  if (!/^\d+$/.test(count.trim()) || Number(count) > 2_147_483_647) return ''
  const value = Number(count)
  const numberFormat = new Intl.NumberFormat('en-PH', { maximumFractionDigits: 1 })
  if (frequency === 'monthly' && value > 0) {
    const estimate = value * 12 / 52
    return `Approx. ${numberFormat.format(estimate)} per week`
  }
  return `Weekly total ${numberFormat.format(frequency === 'daily' ? value * 7 : value)}`
}

export function formatAccountPostingLimit(medium: Partial<Medium>, postType: MediumPostType): string {
  const target = readAccountPostingLimit(medium, postType)
  if (target.reviewAction === 'keep') return 'Review required'
  if (!target.count) return 'Unset'
  if (target.count === '0') return 'Off'
  return `${target.count} / ${frequencyUnits[target.frequency]}`
}

/**
 * Format configured Day/Week/Month caps concisely for summary cards and assignments.
 */
export function formatActivePostingLimit(
  limits: Partial<MediumLimits> | null | undefined,
  postType: MediumPostType,
): string {
  const parts: string[] = []
  for (const unit of PERIOD_UNITS) {
    const value = limits?.[limitFieldKey(postType, unit)]
    if (value === null || value === undefined) continue
    parts.push(value === 0 ? `Off (${unit})` : `${value} / ${unit}`)
  }
  return parts.length ? parts.join(' · ') : 'Unset'
}

/**
 * Check whether an optional override allocation or medium cap permits positive slots.
 */
export function hasPositivePostingLimit(
  limits: Partial<MediumLimits> | null | undefined,
  postType: MediumPostType,
): boolean {
  const values = PERIOD_UNITS.map(unit => limits?.[limitFieldKey(postType, unit)])
  if (values.some(value => value === 0)) return false
  return values.some(value => (value ?? 0) > 0)
}

export function isPostTypeEnabledForMedium(
  mediumLimits: Partial<MediumLimits>,
  allocationLimits: Partial<MediumLimits> | undefined,
  postType: MediumPostType,
): boolean {
  if (PERIOD_UNITS.some(unit => mediumLimits[limitFieldKey(postType, unit)] === 0)) return false
  if (allocationLimits) {
    if (PERIOD_UNITS.some(unit => allocationLimits[limitFieldKey(postType, unit)] === 0)) return false
    if (hasPositivePostingLimit(allocationLimits, postType)) return true
  }
  return hasPositivePostingLimit(mediumLimits, postType)
}

export function slugifyPlatformKey(name: string): string {
  return name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 64)
}

export function publicHttpLink(value: string | null | undefined): string | undefined {
  if (!value) return undefined
  try {
    const url = new URL(value)
    if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) return url.href
  }
  catch {
    return undefined
  }
  return undefined
}
