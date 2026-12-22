export type MediumCategory = 'editorial' | 'social' | 'manual'
export type MediumPostType = 'backlink_post' | 'random_post'
export type PublishedSourceKind = 'article' | 'social_post' | 'manual_task'
export type PostingPeriodUnit = 'day' | 'week' | 'month'
export type PostingFrequency = 'daily' | 'weekly' | 'monthly'

export interface MediumPlatform {
  id: number
  category: MediumCategory
  key: string
  name: string
  is_active: boolean
}

export interface MediumLimits {
  backlink_posts_per_day: number | null
  backlink_posts_per_week: number | null
  backlink_posts_per_month: number | null
  random_posts_per_day: number | null
  random_posts_per_week: number | null
  random_posts_per_month: number | null
}

export interface MediumPostingLimitInput {
  backlink_post_count?: number | null
  backlink_post_frequency?: PostingFrequency | null
  random_post_count?: number | null
  random_post_frequency?: PostingFrequency | null
}

export interface MediumInput extends MediumPostingLimitInput {
  account_name: string
  platform_id: number
  profile_url: string | null
  notes: string
  ai_instructions: string | null
  article_min_words?: number | null
  article_max_words?: number | null
  featured_image_enabled?: boolean
  is_active: boolean
  assigned_website_ids: number[]
}

export interface TelegraphMediumConfig {
  short_name?: string
  author_name?: string
  author_url?: string | null
  access_token?: string | null
  enabled?: boolean
  auto_publish_enabled?: boolean
}

export interface TelegraphMediumStatus {
  configured: boolean
  profile_id: number | null
  short_name: string | null
  author_name: string | null
  author_url: string | null
  has_credentials: boolean
  enabled: boolean
  auto_publish_enabled: boolean
  connection_status: string
  last_verified_at: string | null
}

export interface WordPressComMediumStatus {
  configured: boolean
  connected: boolean
  profile_id: number | null
  client_id: string | null
  has_client_secret: boolean
  credentials_unreadable?: boolean
  credential_warning?: string | null
  timezone: string
  site_id: string | null
  site_url: string | null
  connection_status: string
  granted_scopes: string[]
  default_categories: number[]
  default_tags: number[]
  last_verified_at: string | null
  last_successful_publication: string | null
}

export interface Medium extends MediumInput, MediumLimits {
  backlink_post_limits_need_review?: boolean
  random_post_limits_need_review?: boolean
  id: number
  category: MediumCategory
  platform_key: string
  platform_name: string
  is_archived: boolean
  website_allocations: (MediumLimits & { website_id: number })[]
  created_at: string
  updated_at: string
  social_profiles: { id: number; website_id: number; profile_name: string; platform: string; is_active: boolean }[]
  editorial_profiles: {
    id: number
    website_id: number
    profile_name: string
    platform: string
    is_active: boolean
  }[]
  telegraph?: TelegraphMediumStatus | null
  wordpress_com?: WordPressComMediumStatus | null
  published_count?: number
}

export interface MediumPostingPeriod {
  limit: number | null
  planned: number
  reserved: number
  published: number
  failed: number
  cancelled: number
  remaining: number | null
}

export interface MediumPostingTargets {
  medium_id: number
  date: string
  timezone: string
  backlink_post: { daily: MediumPostingPeriod; weekly: MediumPostingPeriod; monthly: MediumPostingPeriod }
  random_post: { daily: MediumPostingPeriod; weekly: MediumPostingPeriod; monthly: MediumPostingPeriod }
}

export interface ManualPostingTaskInput {
  website_id: number
  post_type: MediumPostType
  scheduled_at: string
  idempotency_key: string
  caption: string
  target_url: string | null
  media_urls: string[]
  instructions: string
}

export interface ManualPostingTask {
  id: number
  reservation_id: number
  medium_id: number
  account_name: string
  profile_url: string | null
  website_id: number
  post_type: MediumPostType
  scheduled_at: string
  status: string
  caption: string
  target_url: string | null
  media_urls: string[]
  instructions: string | null
  published_url: string | null
  completed_at: string | null
}

export interface MediumPublishedItem {
  id: string
  source_kind: PublishedSourceKind
  medium_id: number
  medium_name: string
  medium_category: MediumCategory
  platform_key: string
  platform_name: string
  website_id: number | null
  website_name: string | null
  post_type: MediumPostType
  title: string
  excerpt: string
  published_url: string | null
  target_url: string | null
  status: 'published'
  api_verified: boolean
  administrator_reported: boolean
  published_at: string | null
  article_id: number | null
  social_post_id: number | null
  manual_task_id: number | null
  editor_path: string | null
}

export interface MediumPublishedList {
  items: MediumPublishedItem[]
  total: number
  page: number
  page_size: number
  total_pages: number
}
