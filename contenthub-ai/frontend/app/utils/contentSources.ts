import { DateTime } from 'luxon'
import type { AutomationJob } from '~/types/automation'
import type { ContentSource, ContentSourceType, ContentSourceUsageMode, SportsScheduleItem } from '~/types/contentSources'

export const sourceTypes: Record<ContentSourceType, string> = {
  facebook: 'Facebook profile or page',
  instagram: 'Instagram profile',
  x: 'X / Twitter profile',
  threads: 'Threads profile',
  telegram: 'Telegram channel',
  youtube: 'YouTube channel',
  sports_schedule: 'Sports schedule',
  website_page: 'Website page',
  news_feed: 'News feed',
  rss_feed: 'RSS feed',
  manual_reference: 'Manual reference',
  custom: 'Custom',
}

export const sourceUsageModes: Record<ContentSourceUsageMode, string> = {
  share_original: 'Share original post',
  use_reference: 'Use as reference',
  summarize: 'Summarize information',
  extract_schedule: 'Extract sports schedules',
  generate_ideas: 'Generate original content ideas',
}

export function matchStartManila(match: Pick<SportsScheduleItem, 'starts_at_manila' | 'starts_at'>) {
  const value = match.starts_at_manila || match.starts_at
  if (!value) return null
  const start = DateTime.fromISO(value, { zone: 'utc' }).setZone('Asia/Manila')
  if (!start.isValid) return null
  return { date: start.toFormat('MMM d, yyyy'), time: start.toFormat('h:mm a') }
}

export function refreshInProgress(job: Pick<AutomationJob, 'status'>) {
  return ['pending', 'queued', 'scheduled', 'running', 'deferred'].includes(job.status)
}

export function sourceRefreshError(
  job: Pick<AutomationJob, 'status' | 'error' | 'dependency_reason'>,
  source: Pick<ContentSource, 'retrieval_status' | 'retrieval_message'>,
) {
  if (job.status !== 'completed') return job.dependency_reason || job.error || `Job ${job.status.replaceAll('_', ' ')}`
  if (['ok', 'partial', 'not_modified'].includes(source.retrieval_status)) return null
  return source.retrieval_message || source.retrieval_status.replaceAll('_', ' ')
}
