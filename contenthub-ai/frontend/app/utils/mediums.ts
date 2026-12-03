import type { MediumCategory, MediumPostType } from '~/types/mediums'

export const mediumCategories: Record<MediumCategory, string> = {
  editorial: 'Editorial',
  social: 'Social',
  manual: 'Manual',
}

export const mediumPostTypes: Record<MediumPostType, string> = {
  backlink_post: 'Backlink post',
  random_post: 'Random post',
}

export function parsePostingLimit(value: string | number): number | null {
  const text = String(value).trim()
  if (!text) return null
  if (!/^\d+$/.test(text) || Number(text) > 2_147_483_647) {
    throw new Error('Posting limits must be whole numbers between zero and 2,147,483,647.')
  }
  return Number(text)
}

export function formatPostingLimit(value: number | null): string {
  if (value === null) return 'Unset'
  return value === 0 ? 'Off' : String(value)
}

export function publicHttpLink(value: string | null | undefined): string | undefined {
  if (!value) return undefined
  try {
    const url = new URL(value)
    if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) return url.href
  }
  catch {
    return undefined
  }
  return undefined
}
