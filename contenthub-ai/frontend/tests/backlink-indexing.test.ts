import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import {
  BACKLINK_TIER_LABELS,
  DUPLICATE_MANUAL_PLATFORM_MESSAGE,
  GOOGLE_REQUEST_LABELS,
  GOOGLE_STATUS_LABELS,
  INDEXNOW_STATUS_LABELS,
  VERIFICATION_STATUS_LABELS,
  backlinkStatusColor,
  buildBacklinkIndexingQuery,
  buildManualBacklinkSubmission,
  formatBacklinkPlatform,
  formatBacklinkTier,
  formatWebsiteBacklinkOption,
  validateManualBacklinkInput,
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

  it('formats unclassified tiers and platforms cleanly', () => {
    expect(BACKLINK_TIER_LABELS.unclassified).toBe('Unclassified')
    expect(formatBacklinkTier('unclassified')).toBe('Unclassified')
    expect(formatBacklinkTier('tier_1')).toBe('Tier 1')
    expect(formatBacklinkTier('tier_2')).toBe('Tier 2')
    expect(formatBacklinkTier('tier_3')).toBe('Tier 3')
    expect(formatBacklinkTier(null)).toBe('Unclassified')
    expect(formatBacklinkPlatform('unclassified')).toBe('Unclassified')
    expect(formatBacklinkPlatform('quora')).toBe('quora')
  })

  it('validates simplified manual backlink inputs, unavailable websites, and builds create/edit requests', () => {
    expect(validateManualBacklinkInput({ websiteId: null, url: 'https://example.org/post' })).toContain('website')
    expect(
      validateManualBacklinkInput({
        websiteId: 4,
        url: 'https://linktr.ee/brand-1',
        unavailableWebsiteIds: new Set([4]),
      }),
    ).toBe(DUPLICATE_MANUAL_PLATFORM_MESSAGE)
    expect(validateManualBacklinkInput({ websiteId: 4, url: '' })).toContain('URL')
    expect(validateManualBacklinkInput({ websiteId: 4, url: 'ftp://example.org/post' })).toContain('http')
    expect(validateManualBacklinkInput({ websiteId: 4, url: 'http://localhost/post' })).toContain('public')
    expect(validateManualBacklinkInput({ websiteId: 4, url: 'http://127.0.0.1/post' })).toContain('public')
    expect(validateManualBacklinkInput({ websiteId: 4, url: 'https://forum.example.org/topic/12' })).toBeNull()

    expect(formatWebsiteBacklinkOption('Web 1', false)).toBe('Web 1')
    expect(formatWebsiteBacklinkOption('Web 1', true)).toBe('Web 1 — Already registered')

    expect(
      buildManualBacklinkSubmission({
        websiteId: 4,
        url: '  https://www.quora.com/answer-1  ',
        mediumId: 19,
      }),
    ).toEqual({
      method: 'POST',
      endpoint: '/api/v1/mediums/19/backlinks',
      body: {
        website_id: 4,
        url: 'https://www.quora.com/answer-1',
      },
    })

    expect(
      buildManualBacklinkSubmission({
        websiteId: 4,
        url: 'https://partner.example.org/article',
      }),
    ).toEqual({
      method: 'POST',
      endpoint: '/api/v1/websites/4/backlink-bank',
      body: {
        url: 'https://partner.example.org/article',
      },
    })

    expect(
      buildManualBacklinkSubmission({
        websiteId: 4,
        url: 'https://linktr.ee/brand-updated',
        editingBacklinkId: 88,
      }),
    ).toEqual({
      method: 'PATCH',
      endpoint: '/api/v1/backlink-indexing/88',
      body: {
        url: 'https://linktr.ee/brand-updated',
      },
    })
  })

  it('uses the shared two-field AddBacklinkModal in both Mediums and Website Backlink Bank', () => {
    const modalSource = readFileSync(
      resolve(__dirname, '../app/components/AddBacklinkModal.vue'),
      'utf-8',
    )
    const bankSource = readFileSync(
      resolve(__dirname, '../app/components/WebsiteBacklinkBankTab.vue'),
      'utf-8',
    )
    const mediumsSource = readFileSync(
      resolve(__dirname, '../app/pages/mediums.vue'),
      'utf-8',
    )
    const indexingSource = readFileSync(
      resolve(__dirname, '../app/pages/backlink-indexing.vue'),
      'utf-8',
    )

    // Shared modal has only Website select + URL input, availability disabling, and Save Backlink
    expect(modalSource).toContain('id="add-backlink-website"')
    expect(modalSource).toContain('id="add-backlink-url"')
    expect(modalSource).toContain('backlink-availability')
    expect(modalSource).toContain('formatWebsiteBacklinkOption')
    expect(modalSource).toContain('Save Backlink')
    expect(modalSource).not.toContain('anchor_text')
    expect(modalSource).not.toContain('parent_backlink_id')
    expect(modalSource).not.toContain('backlink_tier')
    expect(modalSource).not.toContain('platform_key')

    // Website Backlink Bank reuses AddBacklinkModal for add & edit, and flags historical duplicates
    expect(bankSource).toContain('<AddBacklinkModal')
    expect(bankSource).toContain('Add Tier Backlinking')
    expect(bankSource).toContain('Edit URL')
    expect(bankSource).toContain('Duplicate review')
    expect(bankSource).not.toContain('Parent Backlink ID')
    expect(bankSource).not.toContain('Destination Target URL')

    // Backlink Indexing exposes Edit URL and Duplicate review badge
    expect(indexingSource).toContain('<AddBacklinkModal')
    expect(indexingSource).toContain('Edit URL')
    expect(indexingSource).toContain('Duplicate review')

    // Manual mediums expose Add Backlink button opening the same shared modal
    expect(mediumsSource).toContain("medium.category === 'manual'")
    expect(mediumsSource).toContain('Add Backlink')
    expect(mediumsSource).toContain('<AddBacklinkModal')
  })
})
