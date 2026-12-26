import { describe, expect, it } from 'vitest'
import { functionChanges, groupFunctions, providerName } from '../app/utils/aiFunctions'
import type { AiFunction } from '../app/types/api'

const rows: AiFunction[] = [
  { key: 'article_generation', group: 'Articles', label: 'Medium articles', provider_id: 4 },
  { key: 'weekly_social_batch', group: 'Social media', label: 'Weekly captions', provider_id: null },
  { key: 'article_correction', group: 'Articles', label: 'Fix with AI', provider_id: 2 },
].map(row => ({
  ...row,
  automatic: 'Automatic',
  description: row.key === 'weekly_social_batch' ? 'Write hashtags' : 'Edit an article',
  provider_types: ['openrouter', 'localai', 'gemini'],
  options: [],
}))

describe('AI function assignments', () => {
  it('keeps the API ordering and searches by group, label and purpose', () => {
    const groups = groupFunctions(rows, '')
    expect(groups.map(group => group.name)).toEqual(['Articles', 'Social media'])
    expect(groups[0]?.items).toEqual([rows[0], rows[2]])
    expect(groupFunctions(rows, ' SOCIAL ')[0]?.items).toEqual([rows[1]])
    expect(groupFunctions(rows, 'Hashtags')[0]?.items).toEqual([rows[1]])
    expect(groupFunctions(rows, 'fix')[0]?.items).toEqual([rows[2]])
    expect(groupFunctions(rows, 'missing')).toEqual([])
  })

  it('sends only changed choices, including explicit resets and edits hidden by search', () => {
    expect(functionChanges(rows, {})).toEqual({})
    expect(functionChanges(rows, {
      article_generation: null,
      weekly_social_batch: 7,
      article_correction: 2,
      obsolete_task: 9,
    })).toEqual({ article_generation: null, weekly_social_batch: 7 })
    expect(functionChanges(rows, { weekly_social_batch: null })).toEqual({})
  })

  it('shows the name of each supported provider', () => {
    expect(['openrouter', 'gemini', 'localai'].map(providerName)).toEqual(['OpenRouter', 'Gemini', 'LocalAI'])
  })
})
