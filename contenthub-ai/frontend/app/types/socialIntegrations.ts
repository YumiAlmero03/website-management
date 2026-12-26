export interface SocialProviderCatalogItem {
  platform_key: string
  display_name: string
  auth_method: string
  supports_businesses: boolean
  implemented: boolean
  status_label: string
  required_scopes: string[]
  optional_scopes: string[]
  api_version: string | null
  notes: string
}

export interface FacebookAppCredentialsStatus {
  app_id_configured: boolean
  app_secret_configured: boolean
  app_id_masked: string | null
  app_secret_masked: string | null
  default_redirect_uri: string
}

export interface SocialBusinessItem {
  id: number
  platform_key: string
  external_business_id: string
  name: string
  page_count: number
  last_synced_at: string | null
}

export interface SocialOAuthConnectionItem {
  id: number
  platform_key: string
  external_user_id: string
  account_name: string
  account_email: string | null
  profile_image_url: string | null
  auth_method: string
  status: string
  include_business_pages: boolean
  api_version: string | null
  granted_permissions: string[]
  missing_permissions: string[]
  token_expires_at: string | null
  expires_soon: boolean
  last_synced_at: string | null
  last_tested_at: string | null
  last_error_code: string | null
  last_error_message: string | null
  business_count: number
  discovered_accounts_count: number
  publishing_permitted_count: number
  migration_review_required: boolean
  migration_note: string | null
  warnings: string[]
  created_at: string
  updated_at: string
}

export interface AccountAuthorizationSummary {
  id: number
  oauth_connection_id: number
  oauth_account_name: string
  oauth_status: string
  business_id: number | null
  business_name: string | null
  relationship_type: string
  publishing_permitted: boolean
  status: string
  tasks: string[]
  granted_permissions: string[]
  token_expires_at: string | null
  last_verified_at: string | null
  last_error_message: string | null
}

export interface AssignedWebsiteSummary {
  website_id: number
  website_name: string
  assignment_id: number
  social_profile_id: number | null
  is_active: boolean
}

export interface SocialPublishingAccountItem {
  id: number
  platform_key: string
  platform_display_name: string
  external_account_id: string
  account_name: string
  account_type: string
  profile_url: string | null
  profile_image_url: string | null
  category: string | null
  medium_id: number | null
  medium_name: string | null
  backlink_frequency_label: string
  random_frequency_label: string
  is_active: boolean
  status: string
  publishing_permitted: boolean
  publishing_readiness_label: string
  permissions: string[]
  business_associations: Array<{
    business_id?: number
    external_business_id?: string
    name?: string
    relationship_type?: string
  }>
  authorizations: AccountAuthorizationSummary[]
  assigned_websites: AssignedWebsiteSummary[]
  is_assigned_to_current_website: boolean
  last_synced_at: string | null
  created_at: string
  updated_at: string
}

export interface SocialIntegrationsOverview {
  providers: SocialProviderCatalogItem[]
  facebook_app: FacebookAppCredentialsStatus
  oauth_connections: SocialOAuthConnectionItem[]
  businesses: SocialBusinessItem[]
  publishing_accounts: SocialPublishingAccountItem[]
}

export interface WebsiteSocialAccountAssignmentItem {
  id: number
  website_id: number
  website_name: string
  publishing_account_id: number
  social_profile_id: number | null
  platform_key: string
  platform_display_name: string
  external_account_id: string
  account_name: string
  profile_url: string | null
  profile_image_url: string | null
  business_portfolios: string[]
  medium_id: number | null
  medium_name: string | null
  backlink_frequency_label: string
  random_frequency_label: string
  connection_status: string
  publishing_permitted: boolean
  publishing_readiness_label: string
  authorizations: AccountAuthorizationSummary[]
  assigned_websites: AssignedWebsiteSummary[]
  is_active: boolean
  website_instructions: string | null
  last_synced_at: string | null
  created_at: string
  updated_at: string
}

export interface WebsiteConnectAccountsResult {
  added_count: number
  removed_count: number
  flagged_posts_count: number
  assignments: WebsiteSocialAccountAssignmentItem[]
}

export function getSocialAccountStatusBadge(status: string): {
  label: string
  color: 'success' | 'info' | 'warning' | 'error' | 'neutral'
} {
  switch (status) {
    case 'publishing_permitted':
      return { label: 'Publishing permitted', color: 'success' }
    case 'connected':
      return { label: 'Connected', color: 'info' }
    case 'discovered':
      return { label: 'Discovered', color: 'warning' }
    case 'missing_permissions':
      return { label: 'Missing permissions', color: 'warning' }
    case 'expiring_soon':
      return { label: 'Expiring soon', color: 'warning' }
    case 'reauthorization_required':
    case 'expired':
      return { label: 'Reauthorization required', color: 'error' }
    case 'disconnected':
      return { label: 'Disconnected', color: 'neutral' }
    default:
      return { label: status.replace(/_/g, ' '), color: 'neutral' }
  }
}
