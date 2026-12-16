export interface WordPressComConnection {
  connected: boolean
  profile_id: number | null
  client_id: string
  has_client_secret: boolean
  credentials_unreadable?: boolean
  credential_warning?: string | null
  redirect_url: string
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

export interface WordPressComAppSettingsInput {
  client_id?: string
  client_secret?: string | null
  timezone?: string
}

export interface WordPressComGlobalConfig {
  redirect_url: string
  default_timezone: string
}

export interface WordPressTaxonomyTerm {
  id: number
  name: string
  slug?: string
}

export interface WordPressComPost {
  id: number
  status: string
  date_gmt: string | null
  link: string | null
  title: { rendered: string } | string
}
