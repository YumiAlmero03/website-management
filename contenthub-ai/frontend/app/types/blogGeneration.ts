export type BlogFrequency = 'daily' | 'weekly' | 'monthly'
export type BlogCategorySource = 'manual' | 'website_scan'
export type BlogCategoryApprovalStatus = 'approved' | 'suggested' | 'rejected'

export interface BlogCategory {
  id: number
  website_id: number
  name: string
  normalized_name: string
  description: string | null
  source: BlogCategorySource
  approval_status: BlogCategoryApprovalStatus
  is_enabled: boolean
  evidence_json: Record<string, unknown> | null
  created_at: string | null
  updated_at: string | null
}

export interface BlogCategoryCreateInput {
  name: string
  description?: string | null
  is_enabled?: boolean
}

export interface BlogCategoryUpdateInput {
  name?: string
  description?: string | null
  is_enabled?: boolean
  approval_status?: BlogCategoryApprovalStatus
}

export interface BlogCategoryDiscoveryResult {
  discovered_count: number
  skipped_existing_count: number
  used_localai: boolean
  categories: BlogCategory[]
}

export interface BlogCategoryOption {
  id: number
  name: string
  is_enabled: boolean
  approval_status: string
}

export interface BlogRejectedCandidate {
  category_id?: number | null
  category_name?: string | null
  primary_keyword: string
  topic?: string | null
  reason: string
  matched_source?: string | null
  similarity_score?: number | null
}

export interface BlogResearchAudit {
  research_provider?: string
  category_id?: number | null
  category_name?: string | null
  topic?: string | null
  search_intent?: string | null
  relevance_reason?: string | null
  supporting_keywords?: string[]
  research_required?: boolean
  reference_urls?: string[]
  selection_reason?: string | null
  rejected_candidates?: BlogRejectedCandidate[]
}

export interface BlogGenerationSettings {
  posts: number
  frequency: BlogFrequency
  publication_time: string
  automatic_generation_enabled: boolean
  generation_day: number
  generation_time: string
  publishing_profile_id: number | null
  article_language: string
  writing_instructions: string
  timezone: string
}

export interface BlogPublishingProfile {
  id: number
  name: string
  platform: string
  destination_url: string | null
  api_url: string | null
  medium_id: number | null
  enabled: boolean
  connection_status: string
  last_verified_at: string | null
}

export interface WeeklyBlogArticle {
  slot_id: number
  planned_at: string
  scheduled_at: string | null
  actual_published_at: string | null
  status: string
  error_message?: string | null
}

export interface BlogGenerationRow extends Omit<WeeklyBlogArticle, 'slot_id'> {
  id: number
  article_id: number | null
  topic_id: number
  primary_keyword: string
  seo_title: string
  blog_title: string
  generation_status: string
  validation_status: string
  approval_status: string
  publishing_status: string
  keyword_status: string
  published_url: string | null
  google_index_status: string | null
  eligible_for_approval: boolean
  category_id: number | null
  category_name: string | null
  selection_reason: string | null
  research_audit: BlogResearchAudit | null
}

export interface BlogGenerationWeek {
  week_start: string
  week_end: string
  timezone: string
  unused_keyword_count: number
  planned_article_count: number
  pending_approval_count: number
  scheduled_article_count: number
  published_article_count: number
  shortage_count: number
  active_category_count: number
  inventory_warning: string | null
  shortage_reasons: string[]
  rejected_candidates: BlogRejectedCandidate[]
  available_categories: BlogCategoryOption[]
  articles: BlogGenerationRow[]
}

export interface BlogBatchApproval {
  approved_count: number
  skipped_count: number
  errors: string[]
}
