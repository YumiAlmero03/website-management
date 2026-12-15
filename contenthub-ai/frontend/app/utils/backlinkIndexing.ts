export const BACKLINK_TIER_LABELS: Record<string, string> = {
  unclassified: 'Unclassified',
  tier_1: 'Tier 1',
  tier_2: 'Tier 2',
  tier_3: 'Tier 3',
}

export function formatBacklinkTier(tier: string | null | undefined): string {
  const key = (tier || '').trim().toLowerCase()
  if (!key) return 'Unclassified'
  return BACKLINK_TIER_LABELS[key] ?? key.replaceAll('_', ' ').toUpperCase()
}

export function formatBacklinkPlatform(platformKey: string | null | undefined): string {
  const key = (platformKey || '').trim().toLowerCase()
  if (!key || key === 'unclassified') return 'Unclassified'
  return key
}

export const GOOGLE_STATUS_LABELS: Record<string, string> = {
  not_checked: 'Not Checked',
  checking: 'Checking',
  indexed: 'Indexed',
  not_indexed: 'Not Indexed',
  canonical_mismatch: 'Canonical Mismatch',
  not_verifiable: 'Not Verifiable',
  inspection_failed: 'Inspection Failed',
}

export const GOOGLE_REQUEST_LABELS: Record<string, string> = {
  not_requested: 'Not Requested',
  ready_to_request: 'Ready to Request',
  requested: 'Requested',
  unsupported: 'Unsupported',
  failed: 'Failed',
}

export const INDEXNOW_STATUS_LABELS: Record<string, string> = {
  not_configured: 'Not Configured',
  not_submitted: 'Not Submitted',
  queued: 'Queued',
  accepted: 'Accepted',
  key_verification_pending: 'Key Verification Pending',
  unsupported: 'Unsupported',
  rate_limited: 'Rate Limited',
  failed: 'Failed',
}

export const TWOINDEX_STATUS_LABELS: Record<string, string> = {
  not_submitted: 'Not Submitted',
  submitting: 'Submitting',
  accepted: 'Accepted',
  already_submitted: 'Already Submitted',
  rate_limited: 'Rate Limited',
  verification_required: 'Verification Required',
  failed: 'Failed',
}

export const VERIFICATION_STATUS_LABELS: Record<string, string> = {
  verified: 'Verified',
  not_found: 'Not Found',
  inaccessible: 'Inaccessible',
  removed: 'Removed',
  not_checked: 'Not Checked',
  verification_failed: 'Verification Failed',
}

export type BacklinkStatusBadgeColor = 'success' | 'info' | 'warning' | 'error' | 'neutral'

export function backlinkStatusColor(status: string): BacklinkStatusBadgeColor {
  if (['indexed', 'accepted', 'verified', 'requested', 'already_submitted'].includes(status)) {
    return 'success'
  }
  if (
    status === 'checking'
    || status === 'queued'
    || status === 'key_verification_pending'
    || status === 'ready_to_request'
  ) {
    return 'info'
  }
  if (
    status === 'not_indexed'
    || status === 'canonical_mismatch'
    || status === 'not_found'
    || status === 'rate_limited'
    || status === 'verification_required'
  ) {
    return 'warning'
  }
  if (
    status === 'failed'
    || status === 'inspection_failed'
    || status === 'verification_failed'
    || status === 'removed'
    || status === 'inaccessible'
  ) {
    return 'error'
  }
  return 'neutral'
}

export interface BacklinkIndexingFilterState {
  websiteId: string
  mediumId: string
  platform: string
  tier: string
  googleStatus: string
  indexNowStatus: string
}

export function buildBacklinkIndexingQuery(
  page: number,
  pageSize: number,
  filters: BacklinkIndexingFilterState,
) {
  return {
    page,
    page_size: pageSize,
    website_id: filters.websiteId ? Number(filters.websiteId) : undefined,
    medium_id: filters.mediumId ? Number(filters.mediumId) : undefined,
    platform_key: filters.platform || undefined,
    backlink_tier: filters.tier || undefined,
    google_index_status: filters.googleStatus || undefined,
    indexnow_status: filters.indexNowStatus || undefined,
  }
}

function isBlockedLocalHost(hostname: string): boolean {
  const host = hostname.trim().toLowerCase().replace(/\.$/, '')
  if (!host) return true
  if (
    host === 'localhost'
    || host === 'localhost.localdomain'
    || host.endsWith('.localhost')
    || host.endsWith('.local')
    || host.endsWith('.internal')
  ) {
    return true
  }
  if (/^(127\.|10\.|0\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host)) {
    return true
  }
  if (host === '::1' || host.startsWith('[') && host.endsWith(']')) {
    const bare = host.replace(/^\[|\]$/g, '')
    if (bare === '::1' || bare.startsWith('fe80:') || bare.startsWith('fc') || bare.startsWith('fd')) {
      return true
    }
  }
  return !host.includes('.') || host.startsWith('.') || host.includes('..')
}

export const DUPLICATE_MANUAL_PLATFORM_MESSAGE
  = 'This website already has a backlink registered for this platform. Please update the existing backlink instead.'

export function formatWebsiteBacklinkOption(name: string, alreadyRegistered: boolean): string {
  return alreadyRegistered ? `${name} — Already registered` : name
}

export function validateManualBacklinkInput(input: {
  websiteId: number | null
  url: string
  unavailableWebsiteIds?: ReadonlySet<number>
}): string | null {
  if (!input.websiteId || !Number.isInteger(input.websiteId) || input.websiteId <= 0) {
    return 'Select a registered website.'
  }
  if (input.unavailableWebsiteIds?.has(input.websiteId)) {
    return DUPLICATE_MANUAL_PLATFORM_MESSAGE
  }
  const trimmed = input.url.trim()
  if (!trimmed) {
    return 'Enter the published backlink URL.'
  }
  if (/\s/.test(trimmed) || trimmed.length > 2048) {
    return 'Enter a valid public http or https URL.'
  }
  let parsed: URL
  try {
    parsed = new URL(trimmed)
  }
  catch {
    return 'Enter a valid public http or https URL.'
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return 'URL must start with http:// or https://.'
  }
  if (parsed.username || parsed.password || isBlockedLocalHost(parsed.hostname)) {
    return 'Enter a valid public website URL.'
  }
  return null
}

export function buildManualBacklinkSubmission(input: {
  websiteId: number
  url: string
  mediumId?: number | null
  editingBacklinkId?: number | null
}): { method: 'POST' | 'PATCH'; endpoint: string; body: Record<string, unknown> } {
  const trimmedUrl = input.url.trim()
  if (input.editingBacklinkId) {
    return {
      method: 'PATCH',
      endpoint: `/api/v1/backlink-indexing/${input.editingBacklinkId}`,
      body: {
        url: trimmedUrl,
      },
    }
  }
  if (input.mediumId) {
    return {
      method: 'POST',
      endpoint: `/api/v1/mediums/${input.mediumId}/backlinks`,
      body: {
        website_id: input.websiteId,
        url: trimmedUrl,
      },
    }
  }
  return {
    method: 'POST',
    endpoint: `/api/v1/websites/${input.websiteId}/backlink-bank`,
    body: {
      url: trimmedUrl,
    },
  }
}
