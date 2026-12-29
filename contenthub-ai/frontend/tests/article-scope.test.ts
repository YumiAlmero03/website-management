import { describe, expect, it } from 'vitest'
import {
  articleRouteForScope,
  buildSelectablePostingMediums,
  canUseEditorialArticleAiImages,
  filterPublishingProfilesForArticle,
  normalizeArticleScope,
  resolveArticleScopeFromEntity,
  resolveArticleScopeFromQuery,
  shouldCheckKeywordUsage,
} from '~/utils/articleScope'

describe('articleScope helpers', () => {
  it('normalizes valid scopes and ignores invalid inputs', () => {
    expect(normalizeArticleScope('website')).toBe('website')
    expect(normalizeArticleScope(' MEDIUM ')).toBe('medium')
    expect(normalizeArticleScope('other')).toBeNull()
    expect(normalizeArticleScope(undefined)).toBeNull()
  })

  it('resolves scope from entity properties cleanly', () => {
    expect(resolveArticleScopeFromEntity({ article_scope: 'medium', medium_id: 2 })).toBe('medium')
    expect(resolveArticleScopeFromEntity({ article_scope: 'website', medium_id: null })).toBe('website')
    expect(resolveArticleScopeFromEntity({ medium_id: 5 })).toBe('medium')
    expect(resolveArticleScopeFromEntity({ medium_id: null })).toBe('website')
    expect(resolveArticleScopeFromEntity(null)).toBe('website')
  })

  it('resolves scope from legacy /articles route query parameters', () => {
    expect(resolveArticleScopeFromQuery({ scope: 'medium' })).toBe('medium')
    expect(resolveArticleScopeFromQuery({ medium_id: '3' })).toBe('medium')
    expect(resolveArticleScopeFromQuery({ blog_week: '2026-12-14' })).toBe('website')
    expect(resolveArticleScopeFromQuery({ publishing_profiles: '1' })).toBe('website')
    expect(resolveArticleScopeFromQuery({ id: '42', website_id: '1' })).toBeNull()
  })

  it('maps scopes to distinct routes', () => {
    expect(articleRouteForScope('website')).toBe('/website-blogs')
    expect(articleRouteForScope('medium')).toBe('/medium-blogs')
  })

  it('only enables website keyword usage checks for Website Blogs', () => {
    expect(shouldCheckKeywordUsage('website')).toBe(true)
    expect(shouldCheckKeywordUsage('medium')).toBe(false)
  })

  it('strictly isolates publishing profiles by website vs medium scope', () => {
    const profiles = [
      { id: 1, platform: 'wordpress', medium_id: null, enabled: true },
      { id: 2, platform: 'blogger', medium_id: null, enabled: false },
      { id: 3, platform: 'telegraph', medium_id: 10, enabled: true },
      { id: 4, platform: 'wordpress_com', medium_id: 20, enabled: true },
      { id: 5, platform: 'wordpress_com', medium_id: 30, enabled: false },
    ]

    expect(filterPublishingProfilesForArticle(profiles, 'website')).toEqual([profiles[0]])
    expect(filterPublishingProfilesForArticle(profiles, 'medium', 10)).toEqual([profiles[2]])
    expect(filterPublishingProfilesForArticle(profiles, 'medium', 20)).toEqual([profiles[3]])
    // Medium 30 is disabled — must not silently fall back to another medium's profile
    expect(filterPublishingProfilesForArticle(profiles, 'medium', 30)).toEqual([])
    expect(filterPublishingProfilesForArticle(profiles, 'medium', null)).toEqual([
      profiles[2],
      profiles[3],
    ])
  })

  it('allows AI image generation only for editorial medium articles in medium-blogs', () => {
    expect(canUseEditorialArticleAiImages({
      scope: 'medium',
      article: { medium_id: 10, article_scope: 'medium', article_type: 'article' },
      articleMediumId: 10,
      editorialMediumIds: [10, 12],
    })).toBe(true)

    // Website blogs, non-editorial mediums, and non-article types must stay excluded.
    expect(canUseEditorialArticleAiImages({
      scope: 'website',
      article: { medium_id: 10, article_scope: 'medium', article_type: 'article' },
      articleMediumId: 10,
      editorialMediumIds: [10],
    })).toBe(false)
    expect(canUseEditorialArticleAiImages({
      scope: 'medium',
      article: { medium_id: 99, article_scope: 'medium', article_type: 'article' },
      articleMediumId: 99,
      editorialMediumIds: [10],
    })).toBe(false)
    expect(canUseEditorialArticleAiImages({
      scope: 'medium',
      article: { medium_id: 10, article_scope: 'medium', article_type: 'content_update' },
      articleMediumId: 10,
      editorialMediumIds: [10],
    })).toBe(false)
    expect(canUseEditorialArticleAiImages({
      scope: 'medium',
      article: { medium_id: null, article_scope: 'medium', article_type: 'article' },
      articleMediumId: null,
      editorialMediumIds: [10],
    })).toBe(false)
  })

  it('builds selectable posting mediums sorted with ready profiles first', () => {
    const mediums = [
      { id: 10, account_name: 'Alpha Blog', platform_name: 'WordPress.com', is_active: true, is_archived: false },
      { id: 20, account_name: 'Raze Telegraph', platform_name: 'Telegraph', is_active: true, is_archived: false },
      { id: 30, account_name: 'Archived Medium', platform_name: 'Telegraph', is_active: false, is_archived: true },
    ]
    const profiles = [
      { id: 1, platform: 'wordpress', medium_id: null, enabled: true, name: 'Site WP' },
      { id: 2, platform: 'telegraph', medium_id: 20, enabled: true, name: 'Raze Telegraph' },
      { id: 3, platform: 'wordpress_com', medium_id: 10, enabled: false, name: 'Alpha Blog' },
      { id: 4, platform: 'wordpress_com', medium_id: 40, enabled: true, name: 'Extra Ready WP' },
    ]

    expect(buildSelectablePostingMediums(mediums, profiles)).toEqual([
      { label: 'Extra Ready WP · wordpress_com (Ready)', value: 40, ready: true },
      { label: 'Raze Telegraph · Telegraph (Ready)', value: 20, ready: true },
      { label: 'Alpha Blog · WordPress.com (Setup needed)', value: 10, ready: false },
    ])
  })
})
