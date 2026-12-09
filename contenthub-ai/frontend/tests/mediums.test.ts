import { describe, expect, it } from 'vitest'
import {
  accountWeeklyTotal,
  buildAccountPostingLimitPayload,
  buildPostingLimitsPayload,
  formatAccountPostingLimit,
  formatActivePostingLimit,
  formatPostingLimit,
  formatPublishedVerification,
  formatPublishedWebsiteLabel,
  isPostTypeEnabledForMedium,
  parsePostingLimit,
  postingFrequencies,
  postingPeriodOptions,
  publicHttpLink,
  publishedSourceKindLabels,
  readAccountPostingLimit,
  readPostingLimitSelection,
  slugifyPlatformKey,
} from '../app/utils/mediums'

describe('medium settings', () => {
  it('preserves the difference between an unset limit and a disabled target', () => {
    expect(parsePostingLimit('')).toBeNull()
    expect(parsePostingLimit('0')).toBe(0)
    expect(parsePostingLimit(' 12 ')).toBe(12)
    expect(formatPostingLimit(null)).toBe('Unset')
    expect(formatPostingLimit(0)).toBe('Off')
  })

  it('saves one count and frequency per account posting type', () => {
    expect(postingFrequencies.map(option => option.value)).toEqual(['daily', 'weekly', 'monthly'])
    expect(buildAccountPostingLimitPayload({
      backlink_post: readAccountPostingLimit(null, 'backlink_post'),
      random_post: { count: '9', frequency: 'monthly', reviewAction: null },
    }, null)).toEqual({
      backlink_post_count: 0,
      backlink_post_frequency: 'daily',
      random_post_count: 9,
      random_post_frequency: 'monthly',
    })

    const medium = { backlink_post_count: 0, backlink_post_frequency: 'weekly' as const }
    expect(formatAccountPostingLimit(medium, 'backlink_post')).toBe('Off')
    expect(buildAccountPostingLimitPayload({
      backlink_post: { count: '', frequency: 'weekly', reviewAction: null },
      random_post: readAccountPostingLimit(medium, 'random_post'),
    }, medium)).toEqual({ backlink_post_count: null, backlink_post_frequency: null })
  })

  it('keeps original legacy limits until that post type is explicitly changed', () => {
    const medium = {
      backlink_posts_per_day: 0,
      backlink_posts_per_week: 3,
      backlink_post_limits_need_review: true,
      random_posts_per_month: 10,
    }
    const backlink = readAccountPostingLimit(medium, 'backlink_post')
    const random = readAccountPostingLimit(medium, 'random_post')
    expect(backlink.reviewAction).toBe('keep')
    expect(random).toEqual({ count: '10', frequency: 'monthly', reviewAction: null })
    expect(formatActivePostingLimit(medium, 'backlink_post')).toBe('Off (day) · 3 / week')
    expect(formatAccountPostingLimit(medium, 'backlink_post')).toBe('Review required')
    expect(buildAccountPostingLimitPayload({ backlink_post: backlink, random_post: random }, medium)).toEqual({})
    expect(buildAccountPostingLimitPayload({
      backlink_post: backlink,
      random_post: { ...random, count: '11' },
    }, medium)).toEqual({ random_post_count: 11, random_post_frequency: 'monthly' })
    expect(() => buildAccountPostingLimitPayload({
      backlink_post: { ...backlink, reviewAction: 'replace' },
      random_post: random,
    }, medium)).toThrow()
    expect(buildAccountPostingLimitPayload({
      backlink_post: { count: '0', frequency: 'weekly', reviewAction: 'replace' },
      random_post: random,
    }, medium)).toEqual({ backlink_post_count: 0, backlink_post_frequency: 'weekly' })
    expect(buildAccountPostingLimitPayload({
      backlink_post: { ...backlink, reviewAction: 'clear' },
      random_post: random,
    }, medium)).toEqual({ backlink_post_count: null, backlink_post_frequency: null })
  })

  it('distinguishes exact weekly totals from a monthly estimate', () => {
    expect(accountWeeklyTotal('2', 'daily')).toBe('Weekly total 14')
    expect(accountWeeklyTotal('5', 'weekly')).toBe('Weekly total 5')
    expect(accountWeeklyTotal('10', 'monthly')).toBe('Approx. 2.3 per week')
    expect(accountWeeklyTotal('0', 'monthly')).toBe('Weekly total 0')
    expect(accountWeeklyTotal('', 'weekly')).toBe('')
  })

  it('preserves simultaneous website allocation limits on save', () => {
    expect(postingPeriodOptions.map(o => o.value)).toEqual(['day', 'month', 'week'])

    expect(
      readPostingLimitSelection(
        {
          backlink_posts_per_day: 1,
          backlink_posts_per_week: 5,
          backlink_posts_per_month: 20,
        },
        'backlink_post',
      ),
    ).toEqual({ day: '1', week: '5', month: '20' })

    expect(readPostingLimitSelection(null, 'random_post')).toEqual({ day: '', week: '', month: '' })

    const payload = buildPostingLimitsPayload(
      { day: '1', week: '3', month: '20' },
      { day: '', week: '', month: '10' },
    )
    expect(payload).toEqual({
      backlink_posts_per_day: 1,
      backlink_posts_per_week: 3,
      backlink_posts_per_month: 20,
      random_posts_per_day: null,
      random_posts_per_week: null,
      random_posts_per_month: 10,
    })

    expect(formatActivePostingLimit(payload, 'backlink_post')).toBe('1 / day · 3 / week · 20 / month')
    expect(formatActivePostingLimit(payload, 'random_post')).toBe('10 / month')
    expect(formatActivePostingLimit({ backlink_posts_per_week: 0 }, 'backlink_post')).toBe('Off (week)')
    expect(formatActivePostingLimit({}, 'backlink_post')).toBe('Unset')
  })

  it('evaluates effective medium and website allocation caps across day, week, and month', () => {
    const medium = {
      backlink_posts_per_day: null,
      backlink_posts_per_week: 4,
      backlink_posts_per_month: null,
      random_posts_per_day: 0,
      random_posts_per_week: null,
      random_posts_per_month: null,
    }
    expect(isPostTypeEnabledForMedium(medium, undefined, 'backlink_post')).toBe(true)
    expect(isPostTypeEnabledForMedium(medium, undefined, 'random_post')).toBe(false)
    expect(
      isPostTypeEnabledForMedium(
        medium,
        {
          backlink_posts_per_day: null,
          backlink_posts_per_week: 0,
          backlink_posts_per_month: null,
          random_posts_per_day: null,
          random_posts_per_week: null,
          random_posts_per_month: null,
        },
        'backlink_post',
      ),
    ).toBe(false)
  })

  it('slugifies new platform names', () => {
    expect(slugifyPlatformKey('Threads Community!')).toBe('threads_community')
    expect(slugifyPlatformKey('  Reddit  ')).toBe('reddit')

  })

  it('rejects negative, fractional, and unsafe integer limits', () => {
    for (const limit of ['-1', '1.5', 'NaN', '9007199254740992']) {
      expect(() => parsePostingLimit(limit)).toThrow()
    }
  })

  it('limits actionable source and profile links to HTTP URLs without credentials', () => {
    expect(publicHttpLink('https://example.test/profile')).toBe('https://example.test/profile')
    expect(publicHttpLink('javascript:alert(1)')).toBeUndefined()
    expect(publicHttpLink('https://user:password@example.test/')).toBeUndefined()
  })

  it('formats published article and post labels while keeping random posts decoupled from websites', () => {
    expect(publishedSourceKindLabels).toEqual({
      article: 'Article',
      social_post: 'Social post',
      manual_task: 'Manual post',
    })
    expect(formatPublishedVerification({ api_verified: true, administrator_reported: false })).toEqual({
      label: 'API verified',
      color: 'success',
    })
    expect(formatPublishedVerification({ api_verified: false, administrator_reported: true })).toEqual({
      label: 'Admin reported',
      color: 'neutral',
    })
    expect(formatPublishedVerification({ api_verified: false, administrator_reported: false })).toEqual({
      label: 'Published',
      color: 'neutral',
    })
    expect(formatPublishedWebsiteLabel({ post_type: 'random_post', website_name: 'SG77', website_id: 2 })).toBe('Random')
    expect(formatPublishedWebsiteLabel({ post_type: 'backlink_post', website_name: 'ByGame', website_id: 1 })).toBe('ByGame')
    expect(formatPublishedWebsiteLabel({ post_type: 'backlink_post', website_name: null, website_id: 5 })).toBe('Website #5')
    expect(formatPublishedWebsiteLabel({ post_type: 'backlink_post', website_name: null, website_id: null })).toBe('—')
  })
})
