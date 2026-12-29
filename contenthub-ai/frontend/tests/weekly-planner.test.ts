import { DateTime } from 'luxon'
import { describe, expect, it } from 'vitest'
import {
  formatCardTimeManila,
  getWeekBounds,
  groupCardsByDay,
  isCardMovable,
  isCardClearable,
  isCardRemovable,
  mapManualTaskToPlannerCard,
  mapSocialPostToPlannerCard,
  mapTopicToPlannerCard,
  moveCardToDateInList,
  slotCard,
  socialApprovalLabel,
  socialApprovalResult,
  weeklyGenerationCounts,
  summarizeCardCounts,
  WEEKDAY_COLUMNS,
} from '../app/utils/weeklyPlanner'
import type { SocialPostItem, Website } from '../app/types/api'
import type { ManualPostingTask, Medium } from '../app/types/mediums'

const websites: Pick<Website, 'id' | 'name' | 'domain'>[] = [
  { id: 1, name: 'Web 1', domain: 'web1.example.com' },
  { id: 2, name: 'Web 2', domain: 'web2.example.com' },
]

it('restores generation counts and keeps site, account and approval distinct', () => {
  const slots = ['queued', 'generating', 'pending_review', 'failed', 'deferred',
    'awaiting_source_update', 'cancelled', 'completed'].map((status, id) => ({
    id, status, weekly_plan_id: 1, medium_id: 10, website_id: 2, account_name: 'Page 2',
    scheduled_at: '2027-01-04T01:00:00Z', content_type: 'backlink_post' as const,
    social_post_id: [2, 7].includes(id) ? id : null, job_id: 1, error: null,
  }))
  expect(weeklyGenerationCounts(slots)).toEqual({
    planned: 8, awaitingApproval: 0, generated: 2, queued: 1, failed: 1, deferred: 1, remaining: 5,
  })
  const card = slotCard(slots[0]!, websites as Website[], [])
  expect(card).toMatchObject({ accountName: 'Page 2', targetWebsiteName: 'Web 2', approvable: false })
  expect(isCardMovable(card)).toBe(false)
  const done = slotCard({ ...slots[7]!, approval_status: 'approved', publishing_status: 'published' },
    websites as Website[], [])
  expect(done.statusBucket).toBe('published')
})

it('keeps a reviewable social source distinct from its approved generation job', () => {
  const slot = {
    id: 17, weekly_plan_id: 2, social_post_id: null, medium_id: 12, website_id: 2,
    account_name: 'Sports Desk', scheduled_at: '2027-01-04T01:00:00Z', job_id: 33,
    content_type: 'backlink_post' as const, status: 'awaiting_approval', error: null,
    proposal_title: 'Playoffs', target_url: 'https://web2.example.com/playoffs',
  }
  const review = slotCard(slot, websites as Website[], [])
  expect(review).toMatchObject({
    approvable: true, title: 'Playoffs', targetUrl: slot.target_url, statusLabel: 'Awaiting approval',
  })
  expect(summarizeCardCounts([review]).pending_review).toBe(1)
  expect(weeklyGenerationCounts([slot]).awaitingApproval).toBe(1)
  expect(isCardClearable(review)).toBe(true)
  const generating = slotCard({ ...slot, status: 'queued', approved_for_generation: true }, websites as Website[], [])
  expect(generating.approvable).toBe(false)
  expect(isCardClearable(generating)).toBe(false)
  expect(isCardClearable({ ...review, slot: undefined, approvedForGeneration: true })).toBe(false)
  expect(slotCard({ ...slot, status: 'expired' }, websites as Website[], []).approvable).toBe(false)
})

const mediums: Medium[] = [
  {
    id: 10,
    category: 'editorial',
    platform_key: 'wordpress',
    platform_name: 'WordPress',
    account_name: 'WordPress Account 01',
    profile_url: null,
    is_active: true,
    is_archived: false,
    notes: '',
    ai_instructions: null,
    backlink_posts_per_day: 1,
    backlink_posts_per_week: null,
    backlink_posts_per_month: null,
    random_posts_per_day: 1,
    random_posts_per_week: null,
    random_posts_per_month: null,
    assigned_website_ids: [1, 2],
    website_allocations: [],
  },
  {
    id: 20,
    category: 'manual',
    platform_key: 'quora',
    platform_name: 'Quora',
    account_name: 'Quora Account 01',
    profile_url: 'https://quora.com/profile/acct1',
    is_active: true,
    is_archived: false,
    notes: '',
    ai_instructions: null,
    backlink_posts_per_day: 1,
    backlink_posts_per_week: null,
    backlink_posts_per_month: null,
    random_posts_per_day: 0,
    random_posts_per_week: null,
    random_posts_per_month: null,
    assigned_website_ids: [1],
    website_allocations: [],
  },
]

describe('Weekly Planner utilities', () => {
  it('routes Blog Planner review states to the article without offering topic approval', () => {
    const topic = {
      id: 15,
      title: 'Planting a vegetable garden',
      focus_keyphrase: 'vegetable garden',
      secondary_keywords_json: [],
      content_category: null,
      status: 'needs_review',
      target_publish_at: null,
      target_url: null,
      article_type: 'seo',
      medium_id: null,
      post_type: null,
      target_content_id: null,
      content_source_id: null,
    }
    const article = { id: 20, website_id: 1, topic_id: topic.id, status: 'needs_review', title: topic.title }
    const scheduled = mapTopicToPlannerCard(
      { ...topic, status: 'approved' }, websites[0]!, websites, mediums,
      new Map([[topic.id, { ...article, status: 'scheduled' }]]),
    )
    expect(scheduled).toMatchObject({ statusBucket: 'scheduled', approvable: false })
    for (const status of ['approved', 'needs_review']) {
      const card = mapTopicToPlannerCard(
        { ...topic, status },
        websites[0]!,
        websites,
        mediums,
        new Map([[topic.id, article]]),
      )
      expect(card).toMatchObject({
        articleId: article.id,
        statusBucket: 'pending_review',
        statusLabel: 'Needs Review',
        approvable: false,
      })
      expect(isCardClearable(card!)).toBe(status !== 'approved')
    }
    for (const status of ['approved', 'awaiting_source_update']) {
      const card = mapTopicToPlannerCard(
        { ...topic, status },
        websites[0]!,
        websites,
        mediums,
        new Map([[topic.id, { ...article, status: 'awaiting_source_update' }]]),
      )
      expect(card).toMatchObject({
        articleId: article.id,
        rawStatus: 'awaiting_source_update',
        statusLabel: 'Awaiting Source Update',
        approvable: false,
      })
    }
  })

  it('computes Monday-to-Sunday bounds with M | T | W | Thu | F | Sat | Sun headers in Asia/Manila', () => {
    const anchor = DateTime.fromISO('2026-12-03T10:00:00', { zone: 'Asia/Manila' })
    const current = getWeekBounds(anchor, 0)
    expect(current.days.map(d => d.shortLabel)).toEqual(['M', 'T', 'W', 'Thu', 'F', 'Sat', 'Sun'])
    expect(current.days[0]?.dateKey).toBe('2026-11-30')
    expect(current.days[6]?.dateKey).toBe('2026-12-06')
    expect(current.dateRangeLabel).toBe('Nov 30 – Dec 6, 2026')
    expect(WEEKDAY_COLUMNS).toHaveLength(7)

    const nextWeek = getWeekBounds(anchor, 1)
    expect(nextWeek.days[0]?.dateKey).toBe('2026-12-07')
    expect(nextWeek.days[6]?.dateKey).toBe('2026-12-13')
    expect(nextWeek.dateRangeLabel).toBe('Dec 7 – 13, 2026')
  })

  it('normalizes Editorial, Social, and Manual cards, resolving Backlink targets vs Random cleanly', () => {
    const topicCard = mapTopicToPlannerCard(
      {
        id: 101,
        website_id: 2,
        title: 'Best betting odds guide',
        focus_keyphrase: 'betting odds',
        secondary_keywords_json: [],
        content_category: null,
        status: 'pending_review',
        target_publish_at: '2026-11-30T01:00:00Z',
        target_url: 'https://web1.example.com/odds',
        article_type: 'seo',
        medium_id: 10,
        post_type: 'backlink_post',
        target_content_id: null,
        content_source_id: null,
      },
      websites[1]!,
      websites,
      mediums,
      new Map(),
    )

    expect(topicCard).not.toBeNull()
    expect(topicCard?.categoryLabel).toBe('Editorial')
    expect(topicCard?.platformName).toBe('WordPress')
    expect(topicCard?.accountName).toBe('WordPress Account 01')
    expect(topicCard?.contentType).toBe('backlink')
    expect(topicCard?.targetWebsiteName).toBe('Web 1')
    expect(topicCard?.dateKey).toBe('2026-11-30')
    expect(topicCard?.timeLabel).toBe('9:00 AM')
    expect(topicCard?.approvable).toBe(true)

    const randomSocial = mapSocialPostToPlannerCard(
      {
        id: 202,
        website_id: 1,
        website_name: 'Web 1',
        website_content_id: null,
        source_title: null,
        source_content_type: null,
        source_featured_media_id: null,
        source_featured_image_url: null,
        focus_keyphrase: null,
        social_profile_id: 5,
        social_profile_name: 'Web 1 FB Page',
        medium_id: 12,
        publishing_method: 'api',
        platform_id: 1,
        platform_key: 'facebook',
        platform_display_name: 'Facebook',
        featured_media_id: null,
        featured_image_url: null,
        media_count: 0,
        media_attachments: [],
        ai_generation_job_id: null,
        ai_provider_id: null,
        generation_model: null,
        prompt_template_id: null,
        title: 'Random community post',
        caption: 'Good morning followers!',
        assembled_content: 'Good morning followers!',
        hashtags: [],
        cta_text: null,
        source_url: null,
        language: 'en',
        character_count: 23,
        character_limit: null,
        validation_warnings: [],
        status: 'approved',
        publishing_status: 'scheduled',
        approved_revision_id: null,
        alternative_captions: [],
        utm_params: {},
        target_url_with_utm: null,
        scheduled_for: '2026-12-01T02:30:00Z',
        display_timezone: 'Asia/Manila',
        published_at: null,
        external_post_id: null,
        published_url: null,
        backlink_target_url: null,
        backlink_status: 'not_checked',
        backlink_checked_at: null,
        google_index_status: null,
        verification_status: 'not_required',
        last_publish_error: null,
        last_publish_attempt_at: null,
        is_manually_edited: false,
        current_version: 1,
        error_message: null,
        approved_by: null,
        approved_at: null,
        rejected_by: null,
        rejected_at: null,
        rejection_reason: null,
        generated_at: null,
        created_at: '2026-11-29T00:00:00Z',
        updated_at: '2026-11-29T00:00:00Z',
      } satisfies SocialPostItem,
      websites,
      mediums,
    )

    expect(randomSocial?.categoryLabel).toBe('Social')
    expect(randomSocial?.mediumId).toBe(12)
    expect(randomSocial?.websiteName).toBe('Web 1')
    expect(randomSocial?.accountName).toBe('Web 1 FB Page')
    expect(randomSocial?.contentType).toBe('random')
    expect(randomSocial?.targetWebsiteName).toBeNull()
    expect(randomSocial?.statusBucket).toBe('scheduled')
    expect(randomSocial?.dateKey).toBe('2026-12-01')

    const manualCard = mapManualTaskToPlannerCard(
      {
        id: 303,
        reservation_id: 901,
        website_id: 1,
        medium_id: 20,
        account_name: 'Quora Account 01',
        profile_url: 'https://quora.com/profile/acct1',
        post_type: 'backlink_post',
        scheduled_at: '2026-12-02T06:15:00Z',
        caption: 'Answer about web1 odds',
        target_url: 'https://web1.example.com/guide',
        media_urls: [],
        instructions: 'Post helpful answer',
        status: 'completed',
        published_url: 'https://quora.com/answer/1',
        completed_at: '2026-12-02T07:00:00Z',
      } satisfies ManualPostingTask,
      websites,
      mediums,
    )

    expect(manualCard?.categoryLabel).toBe('Manual')
    expect(manualCard?.contentType).toBe('backlink')
    expect(manualCard?.targetWebsiteName).toBe('Web 1')
    expect(manualCard?.statusBucket).toBe('published')

    const bounds = getWeekBounds('2026-12-03', 0)
    const grouped = groupCardsByDay([topicCard!, randomSocial!, manualCard!], bounds.days)
    expect(grouped.columns[0]?.cards).toHaveLength(1)
    expect(grouped.columns[1]?.cards).toHaveLength(1)
    expect(grouped.columns[2]?.cards).toHaveLength(1)
    expect(grouped.unscheduled).toHaveLength(0)

    const counts = summarizeCardCounts([topicCard!, randomSocial!, manualCard!])
    expect(counts).toEqual({
      pending_review: 1,
      approved: 0,
      scheduled: 1,
      published: 1,
      failed: 0,
    })
    expect(formatCardTimeManila('2026-12-02T06:15:00Z')).toBe('2:15 PM')
    expect(isCardRemovable(topicCard!)).toBe(true)
    expect(isCardRemovable(randomSocial!)).toBe(true)
    expect(isCardRemovable(manualCard!)).toBe(false)

    const telegraphMedium: Medium = {
      ...mediums[0]!,
      id: 30,
      platform_key: 'telegraph',
      platform_name: 'Telegraph',
      account_name: 'Telegraph Feed',
      telegraph: {
        configured: true,
        profile_id: 9,
        short_name: 'TG',
        author_name: 'Desk',
        author_url: null,
        has_credentials: true,
        enabled: true,
        auto_publish_enabled: true,
        connection_status: 'connected',
        last_verified_at: null,
      },
    }
    const tgCard = mapTopicToPlannerCard(
      {
        id: 404,
        website_id: 1,
        title: 'Telegra.ph Release Note',
        focus_keyphrase: 'release note',
        secondary_keywords_json: [],
        content_category: null,
        status: 'approved',
        target_publish_at: '2026-12-03T01:00:00Z',
        target_url: null,
        article_type: 'seo',
        medium_id: 30,
        post_type: 'random_post',
        target_content_id: null,
        content_source_id: null,
      },
      websites[0]!,
      websites,
      [...mediums, telegraphMedium],
      new Map(),
    )
    expect(tgCard?.platformKey).toBe('telegraph')
    expect(tgCard?.websiteName).toBe('Random')
    expect(tgCard?.targetWebsiteName).toBeNull()
    expect(tgCard?.statusBucket).toBe('approved')
    expect(isCardClearable(tgCard!)).toBe(false)
    expect(isCardRemovable(tgCard!)).toBe(true)
    expect(isCardMovable(tgCard!)).toBe(true)
    expect(isCardMovable(manualCard!)).toBe(false)
    expect(isCardMovable({ statusBucket: 'scheduled', rawStatus: 'publishing' })).toBe(false)

    const randomManual = mapManualTaskToPlannerCard(
      {
        id: 304,
        reservation_id: 902,
        website_id: 1,
        medium_id: 20,
        account_name: 'Quora Account 01',
        profile_url: 'https://quora.com/profile/acct1',
        post_type: 'random_post',
        scheduled_at: '2026-12-04T06:15:00Z',
        caption: 'Neutral developer productivity thread',
        target_url: null,
        media_urls: [],
        instructions: 'Post helpful answer',
        status: 'pending',
        published_url: null,
        completed_at: null,
      } satisfies ManualPostingTask,
      websites,
      mediums,
    )
    expect(randomManual?.websiteName).toBe('Random')
    expect(randomManual?.contentType).toBe('random')
    expect(randomManual?.targetWebsiteName).toBeNull()

    const moved = moveCardToDateInList([tgCard!], tgCard!.uid, '2026-12-05', '2026-12-05T02:30:00Z')
    expect(moved[0]?.dateKey).toBe('2026-12-05')
    expect(moved[0]?.timeLabel).toBe('10:30 AM')
  })
})


it('explains the publishing action for planned, overdue, manual and undated social drafts', () => {
  const api = { publishing_method: 'api', scheduled_for: '2099-07-01T10:00:00Z' }
  const manual = { ...api, publishing_method: 'manual' }
  expect(socialApprovalLabel(api)).toBe('Approve & schedule')
  expect(socialApprovalLabel({ ...api, scheduled_for: '2020-01-01T00:00:00Z' })).toBe('Approve & queue now')
  expect(socialApprovalLabel({ ...api, scheduled_for: null })).toBe('Approve post')
  expect(socialApprovalLabel(manual)).toBe('Approve & set reminder')
  expect(socialApprovalResult({ ...api, publishing_status: 'scheduled' })).toContain('queued')
  expect(socialApprovalResult({ ...manual, publishing_status: 'scheduled' })).toContain('reminder')
})
