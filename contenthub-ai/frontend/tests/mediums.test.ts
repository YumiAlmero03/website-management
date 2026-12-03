import { describe, expect, it } from 'vitest'
import { formatPostingLimit, parsePostingLimit, publicHttpLink } from '../app/utils/mediums'

describe('medium settings', () => {
  it('preserves the difference between an unset limit and a disabled target', () => {
    expect(parsePostingLimit('')).toBeNull()
    expect(parsePostingLimit('0')).toBe(0)
    expect(parsePostingLimit(' 12 ')).toBe(12)
    expect(formatPostingLimit(null)).toBe('Unset')
    expect(formatPostingLimit(0)).toBe('Off')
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
})
