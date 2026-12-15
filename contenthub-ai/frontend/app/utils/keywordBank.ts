export function normalizeKeywordForMatch(raw: string): string {
  const collapsed = raw.trim().replace(/\s+/g, ' ')
  if (!collapsed) return ''
  const alnum = collapsed
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s]+/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  return alnum || collapsed.toLowerCase()
}

export function parsePlannedKeywordsInput(raw: string): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const piece of raw.split(/[\n,]+/)) {
    const cleaned = piece.trim().replace(/\s+/g, ' ').slice(0, 120)
    const key = normalizeKeywordForMatch(cleaned)
    if (!cleaned || !key || seen.has(key)) continue
    seen.add(key)
    result.push(cleaned)
  }
  return result
}

export interface PlannedKeywordClassification {
  validToAdd: string[]
  existingInBank: string[]
  alreadyPlanned: string[]
}

export function classifyPlannedKeywordInput(
  incoming: string[],
  currentKeywordBank: readonly string[],
  plannedKeywords: readonly string[],
): PlannedKeywordClassification {
  const currentKeys = new Set(
    currentKeywordBank.map(normalizeKeywordForMatch).filter(Boolean),
  )
  const plannedKeys = new Set(
    plannedKeywords.map(normalizeKeywordForMatch).filter(Boolean),
  )

  const validToAdd: string[] = []
  const existingInBank: string[] = []
  const alreadyPlanned: string[] = []
  const seenIncoming = new Set<string>()

  for (const raw of incoming) {
    const phrase = raw.trim().replace(/\s+/g, ' ').slice(0, 120)
    const key = normalizeKeywordForMatch(phrase)
    if (!phrase || !key || seenIncoming.has(key)) continue
    seenIncoming.add(key)
    if (currentKeys.has(key)) {
      existingInBank.push(phrase)
    }
    else if (plannedKeys.has(key)) {
      alreadyPlanned.push(phrase)
    }
    else {
      validToAdd.push(phrase)
    }
  }

  return { validToAdd, existingInBank, alreadyPlanned }
}
