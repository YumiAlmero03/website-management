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
