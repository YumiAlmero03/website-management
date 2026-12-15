import type {
  BlogCategory,
  BlogCategoryOption,
  BlogGenerationRow,
} from '~/types/blogGeneration'

export interface PartitionedBlogCategories {
  approved: BlogCategory[]
  suggested: BlogCategory[]
  rejected: BlogCategory[]
}

const SIGNAL_LABELS: Record<string, string> = {
  navigation: 'Navigation',
  blog_category: 'Blog Categories',
  category_archive: 'Category Archive',
  structured_data: 'Structured Data',
  content_hierarchy: 'Content Hierarchy',
  sitemap: 'Sitemap',
  game_classification: 'Game Pages',
  page_classification: 'Page Structure',
}

export function partitionBlogCategories(categories: BlogCategory[]): PartitionedBlogCategories {
  const approved: BlogCategory[] = []
  const suggested: BlogCategory[] = []
  const rejected: BlogCategory[] = []

  for (const category of categories) {
    if (category.approval_status === 'suggested') {
      suggested.push(category)
    }
    else if (category.approval_status === 'rejected') {
      rejected.push(category)
    }
    else {
      approved.push(category)
    }
  }

  const byName = (a: BlogCategory, b: BlogCategory) => a.name.localeCompare(b.name)
  approved.sort((a, b) => Number(b.is_enabled) - Number(a.is_enabled) || byName(a, b))
  suggested.sort(byName)
  rejected.sort(byName)

  return { approved, suggested, rejected }
}

export function buildCategoryFilterOptions(
  availableCategories: BlogCategoryOption[] = [],
  rows: BlogGenerationRow[] = [],
): Array<{ label: string; value: number }> {
  const byId = new Map<number, string>()
  for (const cat of availableCategories) {
    byId.set(cat.id, cat.name)
  }
  for (const row of rows) {
    if (row.category_id && !byId.has(row.category_id)) {
      byId.set(row.category_id, row.category_name || `Category #${row.category_id}`)
    }
  }
  const sorted = Array.from(byId.entries())
    .sort(([, a], [, b]) => a.localeCompare(b))
    .map(([value, label]) => ({ label, value }))
  return [{ label: 'All categories', value: 0 }, ...sorted]
}

export function filterBlogRowsByCategory<T extends { category_id: number | null }>(
  rows: T[],
  categoryId: number,
): T[] {
  if (!categoryId) return rows
  return rows.filter(row => row.category_id === categoryId)
}

export function formatDiscoverySignals(evidence: Record<string, unknown> | null): string[] {
  if (!evidence) return []
  const rawSignals = Array.isArray(evidence.signals) ? evidence.signals : []
  return rawSignals
    .map(item => String(item).trim())
    .filter(Boolean)
    .map(key => SIGNAL_LABELS[key] || key.replace(/_/g, ' '))
}
