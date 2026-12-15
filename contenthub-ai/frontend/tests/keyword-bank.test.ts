import { describe, expect, it } from 'vitest'
import {
  classifyPlannedKeywordInput,
  normalizeKeywordForMatch,
  parsePlannedKeywordsInput,
} from '~/utils/keywordBank'

describe('keyword bank planned keywords helpers', () => {
  it('normalizes whitespace, case, and punctuation consistently', () => {
    expect(normalizeKeywordForMatch('  Live   Sports-Betting PH! ')).toBe('live sports betting ph')
    expect(normalizeKeywordForMatch('')).toBe('')
  })

  it('parses comma- and newline-separated keywords and deduplicates', () => {
    const parsed = parsePlannedKeywordsInput(
      'NBA Odds PH, ufc betting tips\n  nba odds ph \nBoxing Parlay Guide',
    )
    expect(parsed).toEqual(['NBA Odds PH', 'ufc betting tips', 'Boxing Parlay Guide'])
  })

  it('classifies incoming keywords against current Keyword Bank and Planned Keywords', () => {
    const result = classifyPlannedKeywordInput(
      ['Live Sports Betting PH', 'UFC Tips', 'New Tennis Guide', 'new-tennis-guide'],
      ['live sports betting ph', 'PBA Schedule'],
      ['ufc tips'],
    )
    expect(result.existingInBank).toEqual(['Live Sports Betting PH'])
    expect(result.alreadyPlanned).toEqual(['UFC Tips'])
    expect(result.validToAdd).toEqual(['New Tennis Guide'])
  })
})
