export type ContentSourceType =
  | 'facebook' | 'instagram' | 'x' | 'threads' | 'telegram' | 'youtube'
  | 'sports_schedule' | 'website_page' | 'news_feed' | 'rss_feed' | 'manual_reference' | 'custom'

export type ContentSourceUsageMode =
  | 'share_original' | 'use_reference' | 'summarize' | 'extract_schedule' | 'generate_ideas'

export interface ContentSourceInput {
  name: string
  source_type: ContentSourceType
  source_url: string | null
  usage_modes: ContentSourceUsageMode[]
  record_fetch_instructions?: string | null
  instructions: string | null
  platform_instructions: Record<string, string>
  refresh_interval_minutes: number
  is_active: boolean
  website_ids?: number[]
  medium_ids?: number[]
}

export interface ContentSource extends ContentSourceInput {
  id: number
  website_ids: number[]
  medium_ids: number[]
  archived_at: string | null
  last_checked_at: string | null
  last_success_at: string | null
  retry_after_at: string | null
  retrieval_status: string
  retrieval_message: string | null
  last_refresh_counts: {
    retrieved: number
    added: number
    updated: number
    skipped: number
    invalid: number
  } | null
  created_at: string
  updated_at: string
}

export interface ContentSourceItem {
  id: number
  source_id: number
  source_url: string
  original_id: string | null
  title: string
  extracted_text: string
  published_at: string | null
  retrieved_at: string
  content_hash: string
  retrieval_method: string
  structured_data: Record<string, unknown> | null
}

export type SportsStatus = 'scheduled' | 'rescheduled' | 'postponed' | 'cancelled' | 'completed' | 'live' | 'unknown'

export interface SportsScheduleItem {
  id: number
  source_id: number
  source_url: string
  original_id: string
  sport: string
  league: string
  team_a: string
  team_b: string
  starts_at: string | null
  source_timezone: string | null
  starts_at_manila: string | null
  reported_date: string | null
  reported_time: string | null
  status: SportsStatus
  venue: string | null
  updated_at: string
  structured_data: Record<string, unknown> | null
}

export type SportsScheduleInput = Omit<SportsScheduleItem, 'id' | 'source_id' | 'starts_at_manila' | 'reported_date' | 'reported_time' | 'updated_at' | 'structured_data'>

export interface ManualReferenceInput {
  source_url: string
  original_id?: string | null
  title: string
  extracted_text: string
  published_at: string | null
}
