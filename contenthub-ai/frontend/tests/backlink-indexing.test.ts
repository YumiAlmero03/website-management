import { describe, expect, it } from 'vitest'
import {
  GOOGLE_REQUEST_LABELS,
  GOOGLE_STATUS_LABELS,
  INDEXNOW_STATUS_LABELS,
  VERIFICATION_STATUS_LABELS,
  backlinkStatusColor,
  buildBacklinkIndexingQuery,
} from '../app/utils/backlinkIndexing'
import { findModuleByRoute } from '../app/utils/navigation'

describe('Backlink Indexing UI helpers', () => {
  it('enables the Backlink Indexing sidebar module route', () => {
    const mod = findModuleByRoute('/backlink-indexing')
    expect(mod?.implemented).toBe(true)
    expect(mod?.label).toBe('Backlink Indexing')
  })

  it('separates confirmed indexing from IndexNow acceptance and technical errors', () => {
    expect(GOOGLE_STATUS_LABELS.indexed).toBe('Indexed')
    expect(GOOGLE_STATUS_LABELS.canonical_mismatch).toBe('Canonical Mismatch')
    expect(GOOGLE_STATUS_LABELS.not_verifiable).toBe('Not Verifiable')
    expect(INDEXNOW_STATUS_LABELS.accepted).toBe('Accepted')
    expect(GOOGLE_REQUEST_LABELS.ready_to_request).toBe('Ready to Request')
    expect(VERIFICATION_STATUS_LABELS.verified).toBe('Verified')

    expect(backlinkStatusColor('indexed')).toBe('success')
    expect(backlinkStatusColor('accepted')).toBe('success')
    expect(backlinkStatusColor('verified')).toBe('success')
    expect(backlinkStatusColor('ready_to_request')).toBe('info')
    expect(backlinkStatusColor('canonical_mismatch')).toBe('warning')
    expect(backlinkStatusColor('rate_limited')).toBe('warning')
    expect(backlinkStatusColor('inaccessible')).toBe('error')
    expect(backlinkStatusColor('not_verifiable')).toBe('neutral')
  })

  it('builds filter query params while omitting unset filters', () => {
    expect(
      buildBacklinkIndexingQuery(2, 20, {
        websiteId: '14',
        mediumId: '',
        platform: 'wordpress',
        tier: 'tier_1',
        googleStatus: 'not_indexed',
        indexNowStatus: '',
      }),
    ).toEqual({
      page: 2,
      page_size: 20,
      website_id: 14,
      medium_id: undefined,
      platform_key: 'wordpress',
      backlink_tier: 'tier_1',
      google_index_status: 'not_indexed',
      indexnow_status: undefined,
    })
  })
})
