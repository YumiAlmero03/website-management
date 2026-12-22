export type ArticleScope = 'website' | 'medium'

export interface ScopedArticleLike {
  article_scope?: ArticleScope | null
  medium_id?: number | null
  website_blog?: unknown | null
}

export interface ScopedProfileLike {
  id: number
  platform: string
  medium_id: number | null
  enabled: boolean
}

export function normalizeArticleScope(value: unknown): ArticleScope | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  if (normalized === 'website' || normalized === 'medium') return normalized
  return null
}

export function resolveArticleScopeFromEntity(
  article: ScopedArticleLike | null | undefined,
): ArticleScope {
  if (!article) return 'website'
  if (article.article_scope === 'medium' || article.article_scope === 'website') {
    return article.article_scope
  }
  if (article.medium_id != null) return 'medium'
  return 'website'
}

export function resolveArticleScopeFromQuery(
  query: Record<string, unknown>,
): ArticleScope | null {
  const explicit = normalizeArticleScope(query.scope)
  if (explicit) return explicit
  if (
    query.medium_id !== undefined
    && query.medium_id !== null
    && String(query.medium_id).trim() !== ''
  ) {
    return 'medium'
  }
  if (
    query.blog_week !== undefined
    && query.blog_week !== null
    && String(query.blog_week).trim() !== ''
  ) {
    return 'website'
  }
  if (
    query.publishing_profiles !== undefined
    && query.publishing_profiles !== null
    && String(query.publishing_profiles).trim() !== ''
  ) {
    return 'website'
  }
  return null
}

export function articleRouteForScope(scope: ArticleScope): '/website-blogs' | '/medium-blogs' {
  return scope === 'medium' ? '/medium-blogs' : '/website-blogs'
}

export function shouldCheckKeywordUsage(scope: ArticleScope): boolean {
  return scope === 'website'
}

export interface EditorialImageArticleLike extends ScopedArticleLike {
  article_type?: string | null
}

export function canUseEditorialArticleAiImages(params: {
  scope: ArticleScope
  article: EditorialImageArticleLike | null | undefined
  articleMediumId: number | null | undefined
  editorialMediumIds: readonly number[]
}): boolean {
  if (params.scope !== 'medium' || !params.article || params.articleMediumId == null) {
    return false
  }
  if ((params.article.article_type ?? 'article') !== 'article') {
    return false
  }
  return params.editorialMediumIds.includes(params.articleMediumId)
}

export function filterPublishingProfilesForArticle<T extends ScopedProfileLike>(
  profiles: readonly T[],
  scope: ArticleScope,
  articleMediumId?: number | null,
): T[] {
  const enabled = profiles.filter(profile => profile.enabled)
  if (scope === 'website') {
    return enabled.filter(profile => profile.medium_id === null)
  }
  const mediumProfiles = enabled.filter(profile => profile.medium_id !== null)
  if (articleMediumId != null) {
    return mediumProfiles.filter(profile => profile.medium_id === articleMediumId)
  }
  return mediumProfiles
}
