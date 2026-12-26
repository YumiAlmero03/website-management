import type { AiFunction } from '~/types/api'

export type FunctionChoices = Record<string, number | null>

export function providerName(type: string): string {
  return ({ gemini: 'Gemini', openrouter: 'OpenRouter', localai: 'LocalAI' } as Record<string, string>)[type] ?? type
}

export function functionChanges(rows: AiFunction[], choices: FunctionChoices): FunctionChoices {
  return Object.fromEntries(rows
    .filter(row => row.key in choices && choices[row.key] !== row.provider_id)
    .map(row => [row.key, choices[row.key] ?? null]))
}

export function groupFunctions(rows: AiFunction[], search: string) {
  const term = search.trim().toLowerCase()
  const groups = new Map<string, AiFunction[]>()
  for (const row of rows) {
    if (term && ![row.label, row.description, row.group].some(value => value.toLowerCase().includes(term))) continue
    const group = groups.get(row.group) ?? []
    group.push(row)
    groups.set(row.group, group)
  }
  return Array.from(groups, ([name, items]) => ({ name, items }))
}
