import { nextTick, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useBlogTopics, type BlogTopic } from '~/composables/useBlogTopics'

function topic(id: number, websiteId: number, changes: Partial<BlogTopic> = {}): BlogTopic {
  return {
    id, website_id: websiteId, website_name: `Site ${websiteId}`, medium_id: null,
    title: 'Example', status: 'planned', target_publish_at: null, focus_keyphrase: '',
    article_id: null, article_title: null, article_status: null, weekly_blog: false,
    ...changes,
  }
}

describe('blog topics across websites', () => {
  const request = vi.fn()
  beforeEach(() => {
    request.mockReset()
    vi.stubGlobal('useApiClient', () => ({ request }))
  })
  afterEach(() => vi.unstubAllGlobals())

  it.each(['website', 'medium'] as const)('lists %s topics across sites and supports later pages', async (scope) => {
    const queue = useBlogTopics(scope, ref(0))
    const medium_id = scope === 'medium' ? 14 : null
    const items = [topic(1, 5, { medium_id }), topic(2, 8, { medium_id })]
    request.mockResolvedValueOnce({ items, meta: { total_items: 102, total_pages: 2 } })
    await queue.loadTopics(2)

    expect(request).toHaveBeenCalledWith('/api/v1/editorial/blog-topics', {
      query: { scope, view: 'pending', page: 2, page_size: 100, medium_id: undefined },
    })
    expect(queue.topics.value.map(item => item.website_id)).toEqual([5, 8])
    expect(queue.topicPage.value).toBe(2)
    expect(queue.topicTotal.value).toBe(102)
  })

  it('uses the owning website for creation and opens existing drafts without approving topics', async () => {
    const queue = useBlogTopics('medium', ref(0))
    expect(await queue.articleIdForTopic(topic(3, 7))).toBeNull()
    expect(await queue.articleIdForTopic(topic(4, 8, { article_id: 33 }))).toBe(33)
    expect(request).not.toHaveBeenCalled()
    request.mockResolvedValueOnce({ id: 45, website_id: 8, topic_id: 5, status: 'draft' })
    expect(await queue.articleIdForTopic(topic(5, 8, { status: 'approved' }))).toBe(45)
    expect(request).toHaveBeenCalledWith('/api/v1/editorial/websites/8/topics/5/article', { method: 'POST' })
  })

  it('keeps the medium filter and ignores a slower response for the previous view', async () => {
    const filter = ref(0)
    const queue = useBlogTopics('medium', filter)
    const first = Promise.withResolvers<unknown>()
    request.mockReturnValueOnce(first.promise)
    const initial = queue.loadTopics()
    const article = topic(7, 4, { medium_id: 12, article_id: 15, article_status: 'published' })
    const meta = { total_items: 1, total_pages: 1 }
    request.mockResolvedValueOnce({ items: [article], meta })
    filter.value = 12
    queue.topicView.value = 'articles'
    await nextTick()
    first.resolve({ items: [topic(1, 2)], meta })
    await initial
    expect(request).toHaveBeenLastCalledWith('/api/v1/editorial/blog-topics', {
      query: { scope: 'medium', view: 'articles', medium_id: 12, page: 1, page_size: 100 },
    })
    expect(queue.topics.value).toEqual([article])
  })
})
