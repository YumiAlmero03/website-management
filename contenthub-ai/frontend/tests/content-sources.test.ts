import { afterEach, describe, expect, it, vi } from 'vitest'
import { useContentSourcesApi } from '~/composables/useContentSourcesApi'
import { matchStartManila, refreshInProgress, sourceRefreshError } from '~/utils/contentSources'
import { getDraftStatusMeta } from '~/utils/ai'
import { normalizeManualTaskStatus, normalizeSocialStatus, normalizeTopicStatus } from '~/utils/weeklyPlanner'

afterEach(() => { vi.unstubAllGlobals() })

describe('Content source records', () => {
  it('sends separate fetching and writing instructions and targets just the selected source', async () => {
    const request = vi.fn().mockResolvedValue({})
    vi.stubGlobal('useApiClient', () => ({ request }))
    const api = useContentSourcesApi()
    const changes = {
      website_ids: [2, 3],
      medium_ids: [4],
      record_fetch_instructions: 'Extract the latest event with its start time and venue.',
      instructions: 'Write a preview of the event.',
    }
    await api.save(7, changes)
    expect(request).toHaveBeenLastCalledWith('/api/v1/content-sources/7', { method: 'PATCH', body: changes })
    await api.refresh(7, 3)
    expect(request).toHaveBeenLastCalledWith('/api/v1/content-sources/7/refresh', { method: 'POST', body: { website_id: 3 } })
    await api.get(7)
    expect(request).toHaveBeenLastCalledWith('/api/v1/content-sources/7')
    await api.sports(7)
    expect(request).toHaveBeenLastCalledWith('/api/v1/content-sources/7/sports', { query: { limit: 200 } })
  })

  it('shows the Manila calendar day across midnight and keeps uncertain times unconfirmed', () => {
    const utc = '2026-12-15T16:00:00Z'
    const displayed = { date: 'Dec 16, 2026', time: '12:00 AM' }
    expect(matchStartManila({ starts_at: utc, starts_at_manila: null })).toEqual(displayed)
    expect(matchStartManila({ starts_at: utc, starts_at_manila: '2026-12-16T00:00:00+08:00' })).toEqual(displayed)
    expect(matchStartManila({ starts_at: null, starts_at_manila: null })).toBeNull()
    expect(matchStartManila({ starts_at: 'TBD', starts_at_manila: null })).toBeNull()
  })

  it('shows the retrieval failure when the worker finishes with an extraction error', () => {
    const job = { status: 'completed', error: null, dependency_reason: null } as const
    const source = { retrieval_status: 'extraction_error', retrieval_message: 'LocalAI returned invalid JSON.' }
    expect(refreshInProgress({ status: 'queued' })).toBe(true)
    expect(refreshInProgress({ status: 'deferred' })).toBe(true)
    expect(refreshInProgress(job)).toBe(false)
    expect(sourceRefreshError(job, source)).toBe(source.retrieval_message)
    expect(sourceRefreshError({ ...job, status: 'blocked', dependency_reason: 'Worker unavailable' }, source)).toBe('Worker unavailable')
    expect(sourceRefreshError(job, { ...source, retrieval_status: 'partial' })).toBeNull()
    expect(sourceRefreshError(job, { ...source, retrieval_status: 'not_modified' })).toBeNull()
  })

  it('excludes unfilled match slots from weekly approval for every destination', () => {
    const status = 'awaiting_source_update'
    const waiting = { bucket: 'pending_review', label: 'Awaiting Source Update', approvable: false }
    expect(normalizeTopicStatus(status)).toEqual(waiting)
    expect(normalizeSocialStatus({ status, publishing_status: 'scheduled' })).toEqual(waiting)
    expect(normalizeManualTaskStatus(status).label).toBe(waiting.label)
    expect(getDraftStatusMeta(status).label).toBe(waiting.label)
  })
})
