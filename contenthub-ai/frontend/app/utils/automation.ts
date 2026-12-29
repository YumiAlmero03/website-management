import { DateTime } from 'luxon'
import type {
  AutomationFrequency,
  AutomationJob,
  AutomationJobAction,
  AutomationKind,
  AutomationResult,
  AutomationRuleInput,
  AutomationRuleStatus,
} from '~/types/automation'

export const automationLabels: Record<AutomationKind, string> = {
  resource_guardian: 'Resource Guardian monitoring',
  maintenance: 'System maintenance',
  google_submit: 'Google URL & sitemap submission',
  scan: 'Website scanning',
  keywords: 'Keyword extraction',
  approval_prep: 'Content approval preparation',
  social_drafts: 'Social draft generation',
  social_publish: 'Approved social publishing',
  index_recheck: 'Google index status rechecks',
  backlink: 'Social backlink verification',
  search_console: 'Search Console refresh',
  weekly_plan: 'Weekly editorial plans',
  monthly_plan: 'Monthly editorial plans',
  content_gaps: 'Content gap analysis',
  keyword_opportunities: 'Keyword opportunities',
  article_generate: 'Article generation',
  article_seo: 'Article SEO validation',
  article_publish: 'Article publishing',
  website_blog_prepare: 'Weekly website blog generation',
  website_blog_publish: 'Scheduled website blog publication',
  planned_keywords_generate: 'Planned keyword generation',
  daily_report: 'Daily activity report',
  content_source_refresh: 'Content source refresh',
  sports_schedule_sync: 'Sports schedule sync',
  backlink_prepare: 'Backlink content preparation',
  random_prepare: 'Random content preparation',
  medium_targets: 'Medium posting targets',
  medium_editorial_plan: 'Medium editorial planning',
  manual_task_creation: 'Manual task creation',
  backlink_detect: 'New backlink detection',
  backlink_verify: 'Backlink verification',
  backlink_live_check: 'Backlink link existence check',
  backlink_indexnow: 'IndexNow submission',
  backlink_google_inspect: 'Backlink Google inspection',
  backlink_index_recheck: 'Backlink index rechecks',
}

type StatusColor = 'neutral' | 'primary' | 'info' | 'success' | 'warning' | 'error'
export const automationStatuses: Record<AutomationRuleStatus, { label: string; color: StatusColor }> = {
  disabled: { label: 'Disabled', color: 'neutral' },
  idle: { label: 'Idle', color: 'neutral' },
  paused: { label: 'Paused', color: 'warning' },
  pending: { label: 'Pending', color: 'neutral' },
  scheduled: { label: 'Scheduled', color: 'info' },
  queued: { label: 'Queued', color: 'info' },
  running: { label: 'Running', color: 'primary' },
  skipped: { label: 'Skipped', color: 'neutral' },
  completed: { label: 'Completed', color: 'success' },
  failed: { label: 'Failed', color: 'error' },
  deferred: { label: 'Deferred', color: 'warning' },
  blocked: { label: 'Blocked', color: 'warning' },
  cancelled: { label: 'Cancelled', color: 'neutral' },
  needs_verification: { label: 'Needs verification', color: 'warning' },
}

export const jobStatuses = [
  'pending', 'scheduled', 'queued', 'running', 'completed', 'skipped', 'failed',
  'deferred', 'blocked', 'cancelled', 'needs_verification',
] as const

export const frequencyLabels: Record<AutomationFrequency, string> = {
  hourly: 'Hourly',
  daily: 'Daily',
  weekly: 'Weekly',
  monthly: 'Monthly',
  interval: 'Custom interval',
  specific_days: 'Specific days',
}

export const weekdays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

export function describeSchedule(rule: AutomationRuleInput): string {
  switch (rule.frequency) {
    case 'hourly':
      return `Hourly at :${rule.time.split(':')[1]}`
    case 'interval':
      return `Every ${rule.interval_minutes} min`
    case 'monthly':
      return `Monthly on day ${rule.day_of_month} at ${rule.time}`
    case 'weekly':
      return `Weekly · ${weekdays[rule.weekdays[0] ?? 0]} at ${rule.time}`
    case 'specific_days':
      return `${rule.weekdays.map(day => weekdays[day]).join(', ')} at ${rule.time}`
    default:
      return `Daily at ${rule.time}`
  }
}

export function dateBoundary(date: string, end: boolean, timezone: string): string | undefined {
  if (!date) return undefined
  const local = DateTime.fromISO(date, { zone: timezone })
  if (!local.isValid) return undefined
  return (end ? local.endOf('day') : local.startOf('day')).toUTC().toISO() ?? undefined
}

export function jobDuration(job: AutomationJob): string {
  if (!job.started_at || !job.finished_at) return '—'
  const seconds = Math.max(0, Math.floor((Date.parse(job.finished_at) - Date.parse(job.started_at)) / 1000))
  if (!Number.isFinite(seconds)) return '—'
  if (seconds < 60) return `${seconds}s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`
  return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds % 3600 / 60)}m`
}

export function summarizeResult(result: AutomationResult | null): string | null {
  const summary = result?.summary
  return typeof summary === 'string' && summary.trim() ? summary : null
}

export function intendedActions(result: AutomationResult | null): string[] {
  const actions = result?.intended_actions
  return Array.isArray(actions) ? actions.filter((entry): entry is string => typeof entry === 'string') : []
}

export function operationCount(result: AutomationResult | null, keys: string[]): number | null {
  for (const key of keys) {
    const value = result?.[key]
    if (typeof value === 'number' && Number.isFinite(value) && value >= 0) return value
  }
  return null
}

export function visibleJobActions(job: Pick<AutomationJob, 'status' | 'error_code'>): AutomationJobAction[] {
  if (job.status === 'pending' && job.error_code === 'OPERATOR_PAUSE') return ['resume', 'cancel']
  if (job.status === 'failed' || job.status === 'blocked') return ['retry']
  if (['pending', 'scheduled', 'queued', 'deferred'].includes(job.status)) return ['pause', 'cancel']
  return []
}

export function getRuleInput(rule: AutomationRuleInput): AutomationRuleInput {
  return {
    enabled: rule.enabled,
    frequency: rule.frequency,
    timezone: rule.timezone,
    notes: rule.notes ?? '',
    time: rule.time,
    weekdays: [...rule.weekdays],
    day_of_month: rule.day_of_month,
    interval_minutes: rule.interval_minutes,
    priority: rule.priority,
    max_attempts: rule.max_attempts,
  }
}

export function automationTarget(job: Pick<AutomationJob, 'website_id' | 'website_name'>): string {
  return job.website_id === null ? 'Global' : job.website_name || `Website #${job.website_id}`
}
