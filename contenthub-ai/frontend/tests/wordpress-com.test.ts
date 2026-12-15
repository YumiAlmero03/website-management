import { describe, expect, it, vi } from 'vitest'
import {
  formatDateTime,
  humanizeCategory,
  manilaDateTimeToUtc,
  utcToManilaDateTimeInput,
} from '~/utils/format'

describe('WordPress.com frontend utilities and API client', () => {
  it('humanizes wordpress_com cleanly and converts Asia/Manila <-> UTC accurately', () => {
    expect(humanizeCategory('wordpress_com')).toBe('WordPress.com')
    expect(humanizeCategory('reconciliation_required')).toBe('Reconciliation Required')

    const utcIso = manilaDateTimeToUtc('2026-12-20T14:30')
    expect(utcIso).toBe('2026-12-20T06:30:00Z')
    expect(utcToManilaDateTimeInput(utcIso)).toBe('2026-12-20T14:30')
    expect(utcToManilaDateTimeInput('2026-12-20 06:30:00')).toBe('2026-12-20T14:30')
    expect(utcToManilaDateTimeInput(null)).toBe('')
    expect(formatDateTime('2026-12-20T06:30:00Z', 'Asia/Manila')).toContain('14:30')
  })

  it('routes WordPress.com API calls to the expected backend endpoints without passwords', async () => {
    const requestMock = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('useApiClient', () => ({ request: requestMock }))

    const { useWordPressComApi } = await import('~/composables/useWordPressComApi')
    const wpApi = useWordPressComApi()

    await wpApi.config()
    await wpApi.status(6)
    await wpApi.saveSettings(6, { client_id: 'wp-client', client_secret: 'wp-secret', timezone: 'Asia/Manila' })
    await wpApi.connect(6, 7)
    await wpApi.completeCallback({ state: 'st-1', code: 'cd-1', error: null })
    await wpApi.test(6)
    await wpApi.disconnect(6)
    await wpApi.taxonomy(6, 'categories')
    await wpApi.posts(6, 'future')
    await wpApi.saveDefaults(6, [10], [20])
    await wpApi.reschedulePost(6, 321, '2026-12-20T06:30:00Z')
    await wpApi.cancelPost(6, 321)
    await wpApi.updatePost(6, 321, { title: 'Updated', categories: [10] })
    await wpApi.reconcilePublication(99)

    expect(requestMock).toHaveBeenNthCalledWith(1, '/api/v1/editorial/wordpress-com/config')
    expect(requestMock).toHaveBeenNthCalledWith(2, '/api/v1/editorial/wordpress-com/mediums/6')
    expect(requestMock).toHaveBeenNthCalledWith(
      3,
      '/api/v1/editorial/wordpress-com/mediums/6/settings',
      { method: 'PUT', body: { client_id: 'wp-client', client_secret: 'wp-secret', timezone: 'Asia/Manila' } },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      4,
      '/api/v1/editorial/wordpress-com/mediums/6/connect',
      { method: 'POST', body: { website_id: 7 } },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      5,
      '/api/v1/editorial/wordpress-com/callback/complete',
      { method: 'POST', body: { state: 'st-1', code: 'cd-1', error: null } },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      6,
      '/api/v1/editorial/wordpress-com/mediums/6/test',
      { method: 'POST' },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      7,
      '/api/v1/editorial/wordpress-com/mediums/6',
      { method: 'DELETE' },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      8,
      '/api/v1/editorial/wordpress-com/mediums/6/taxonomy/categories',
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      9,
      '/api/v1/editorial/wordpress-com/mediums/6/posts',
      { query: { post_status: 'future' } },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      10,
      '/api/v1/editorial/wordpress-com/mediums/6/defaults',
      { method: 'PUT', body: { categories: [10], tags: [20] } },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      11,
      '/api/v1/editorial/wordpress-com/mediums/6/posts/321/reschedule',
      { method: 'POST', body: { scheduled_at: '2026-12-20T06:30:00Z' } },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      12,
      '/api/v1/editorial/wordpress-com/mediums/6/posts/321/cancel',
      { method: 'POST' },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      13,
      '/api/v1/editorial/wordpress-com/mediums/6/posts/321',
      { method: 'PUT', body: { title: 'Updated', categories: [10] } },
    )
    expect(requestMock).toHaveBeenNthCalledWith(
      14,
      '/api/v1/editorial/wordpress-com/publications/99/reconcile',
      { method: 'POST' },
    )

    await wpApi.connect(6, 7, true)
    expect(requestMock).toHaveBeenLastCalledWith(
      '/api/v1/editorial/wordpress-com/mediums/6/connect',
      { method: 'POST', body: { website_id: 7, request_global_scope: true } },
    )

    vi.unstubAllGlobals()
  })
})
