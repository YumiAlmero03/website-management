export type MediumCategory = 'editorial' | 'social' | 'manual'
export type MediumPostType = 'backlink_post' | 'random_post'

export interface MediumPlatform {
  id: number
  category: MediumCategory
  key: string
  name: string
  is_active: boolean
}

export interface MediumLimits {
  backlink_posts_per_day: number | null
  backlink_posts_per_month: number | null
  random_posts_per_day: number | null
  random_posts_per_month: number | null
}

export interface MediumInput extends MediumLimits {
  account_name: string
  platform_id: number
  profile_url: string | null
  notes: string
  is_active: boolean
  assigned_website_ids: number[]
}

export interface Medium extends MediumInput {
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
  backlink_post: { daily: MediumPostingPeriod; monthly: MediumPostingPeriod }
  random_post: { daily: MediumPostingPeriod; monthly: MediumPostingPeriod }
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
