import { describe, expect, it } from 'vitest'
import type { BlogCategory, BlogGenerationRow } from '~/types/blogGeneration'
import {
  buildCategoryFilterOptions,
  filterBlogRowsByCategory,
  formatDiscoverySignals,
  partitionBlogCategories,
} from '~/utils/blogGeneration'

function makeCategory(overrides: Partial<BlogCategory>): BlogCategory {
  return {
    id: 1,
    website_id: 1,
    name: 'Casino',
    normalized_name: 'casino',
    description: null,
    source: 'manual',
    approval_status: 'approved',
    is_enabled: true,
    evidence_json: null,
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

describe('blogGeneration utilities', () => {
  it('partitions categories into approved (enabled first), suggested, and rejected', () => {
    const categories = [
      makeCategory({ id: 1, name: 'Slots', is_enabled: false, approval_status: 'approved' }),
      makeCategory({ id: 2, name: 'Casino', is_enabled: true, approval_status: 'approved' }),
      makeCategory({ id: 3, name: 'Fishing Games', source: 'website_scan', approval_status: 'suggested', is_enabled: false }),
      makeCategory({ id: 4, name: 'Promos', source: 'website_scan', approval_status: 'rejected', is_enabled: false }),
      makeCategory({ id: 5, name: 'Arcade', is_enabled: true, approval_status: 'approved' }),
    ]

    const result = partitionBlogCategories(categories)
    expect(result.approved.map(c => c.name)).toEqual(['Arcade', 'Casino', 'Slots'])
    expect(result.suggested.map(c => c.name)).toEqual(['Fishing Games'])
    expect(result.rejected.map(c => c.name)).toEqual(['Promos'])
  })

  it('builds category filter options including row-only historical categories', () => {
    const options = buildCategoryFilterOptions(
      [
        { id: 10, name: 'Sports', is_enabled: true, approval_status: 'approved' },
        { id: 11, name: 'Casino', is_enabled: true, approval_status: 'approved' },
      ],
      [
        {
          id: 1,
          article_id: 5,
          topic_id: 6,
          planned_at: '2026-12-16T01:00:00Z',
          scheduled_at: null,
          actual_published_at: null,
          status: 'planned',
          primary_keyword: 'archived game guide',
          seo_title: 'archived game guide',
          blog_title: 'archived game guide',
          generation_status: 'planned',
          validation_status: 'pending',
          approval_status: 'pending',
          publishing_status: 'pending',
          keyword_status: 'reserved',
          published_url: null,
          google_index_status: null,
          eligible_for_approval: false,
          category_id: 99,
          category_name: 'Legacy Guides',
          selection_reason: null,
          research_audit: null,
        } satisfies BlogGenerationRow,
      ],
    )

    expect(options).toEqual([
      { label: 'All categories', value: 0 },
      { label: 'Casino', value: 11 },
      { label: 'Legacy Guides', value: 99 },
      { label: 'Sports', value: 10 },
    ])
  })

  it('filters weekly rows by category id and returns all rows for 0', () => {
    const rows = [
      { id: 1, category_id: 10 },
      { id: 2, category_id: 20 },
      { id: 3, category_id: null },
    ]
    expect(filterBlogRowsByCategory(rows, 0)).toHaveLength(3)
    expect(filterBlogRowsByCategory(rows, 10).map(r => r.id)).toEqual([1])
    expect(filterBlogRowsByCategory(rows, 99)).toEqual([])
  })

  it('formats discovery evidence signals into human labels', () => {
    expect(
      formatDiscoverySignals({
        signals: ['navigation', 'structured_data', 'sitemap', 'custom_signal'],
      }),
    ).toEqual(['Navigation', 'Structured Data', 'Sitemap', 'custom signal'])
    expect(formatDiscoverySignals(null)).toEqual([])
  })
})
