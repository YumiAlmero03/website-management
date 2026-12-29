import type { PaginationMeta } from '~/types/api'

export type AutomationKind =
  | 'maintenance'
  | 'google_submit'
  | 'resource_guardian'
  | 'scan'
  | 'keywords'
  | 'approval_prep'
  | 'social_drafts'
  | 'social_publish'
  | 'index_recheck'
  | 'backlink'
  | 'search_console'
  | 'weekly_plan'
  | 'monthly_plan'
  | 'content_gaps'
  | 'keyword_opportunities'
  | 'article_generate'
  | 'article_seo'
  | 'article_publish'
  | 'website_blog_prepare'
  | 'website_blog_publish'
  | 'planned_keywords_generate'
  | 'daily_report'
  | 'content_source_refresh'
  | 'sports_schedule_sync'
  | 'backlink_prepare'
  | 'random_prepare'
  | 'medium_targets'
  | 'medium_editorial_plan'
  | 'manual_task_creation'
  | 'backlink_detect'
  | 'backlink_verify'
  | 'backlink_live_check'
  | 'backlink_indexnow'
  | 'backlink_google_inspect'
  | 'backlink_index_recheck'

export type AutomationFrequency = 'hourly' | 'daily' | 'weekly' | 'monthly' | 'interval' | 'specific_days'

export type AutomationJobStatus =
  | 'pending'
  | 'scheduled'
  | 'queued'
  | 'running'
  | 'completed'
  | 'skipped'
  | 'failed'
  | 'deferred'
  | 'blocked'
  | 'cancelled'
  | 'needs_verification'

export type AutomationRuleStatus = AutomationJobStatus | 'disabled' | 'idle' | 'paused'
export type AutomationJobAction = 'pause' | 'resume' | 'cancel' | 'retry'
export type AutomationResult = Record<string, unknown>

export interface AutomationSettings {
  managed: boolean
  paused: boolean
  scheduler_checked_at: string | null
  worker_checked_at: string | null
  worker_available: boolean
  retention_days: number
}

export interface AutomationRuleInput {
  enabled: boolean
  frequency: AutomationFrequency
  timezone: string
  notes: string
  time: string
  weekdays: number[]
  day_of_month: number
  interval_minutes: number
  priority: number
  max_attempts: number
}

export interface AutomationRule extends AutomationRuleInput {
  id: number | null
  scope: 'website' | 'source' | 'medium' | 'global'
  review_reason: string | null
  approval_required: boolean
  kind: AutomationKind
  label: string
  next_run_at: string | null
  last_run_at: string | null
  status: AutomationRuleStatus
  readiness: {
    ready: boolean
    reason: string | null
  }
  last_result: AutomationResult | null
}

export interface AutomationJob {
  id: number
  website_id: number | null
  website_name: string | null
  position: number | null
  kind: AutomationKind
  status: AutomationJobStatus
  progress: number
  attempt_count: number
  max_attempts: number
  scheduled_at: string
  created_at: string
  updated_at: string
  started_at: string | null
  finished_at: string | null
  worker_id: string | null
  heartbeat_at: string | null
  lease_expires_at: string | null
  dry_run: boolean
  result: AutomationResult | null
  error: string | null
  error_code: string | null
  dependency_reason: string | null
}

export interface AutomationJobList {
  items: AutomationJob[]
  meta: PaginationMeta
}

export interface DailyActivity {
  date: string
  timezone: string
  websites_scanned: number
  new_content: number
  updated_content: number
  keywords_extracted: number
  pending_content_approvals: number
  social_drafts_generated: number
  pending_social_approvals: number
  published_posts: number
  urls_inspected: number
  newly_indexed_urls: number
  backlinks_verified: number
  failed_tasks: number
  deferred_tasks: number
  blocked_dependencies: number
  gemini_requests: number
  gemini_input_tokens: number
  gemini_output_tokens: number
  resource_guardian_events: number
}
