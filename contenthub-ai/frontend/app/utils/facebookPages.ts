import type { TargetResourceOption } from '~/types/api'

export function facebookNames(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((name): name is string => typeof name === 'string' && !!name.trim()) : []
}

export function filterFacebookPages(pages: TargetResourceOption[], portfolio: string, search: string) {
  const term = search.toLowerCase().trim()
  return pages.filter((page) => {
    const names = facebookNames(page.metadata.business_portfolios)
    if (portfolio && !names.includes(portfolio)) return false
    return !term || [page.name, page.target_id, ...names].some(name => name.toLowerCase().includes(term))
  })
}
