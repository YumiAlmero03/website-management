import { ref, watch, type Ref } from 'vue'
import type { PaginationMeta } from '~/types/api'
import type { ArticleScope } from '~/utils/articleScope'
import { extractErrorMessage } from '~/utils/format'

export interface BlogTopic {
  id: number
  website_id: number
  website_name: string
  medium_id: number | null
  title: string
  status: string
  target_publish_at: string | null
  article_id: number | null
  article_title: string | null
  article_status: string | null
  focus_keyphrase: string
  weekly_blog: boolean
}

interface BlogArticle {
  id: number
  website_id: number
  topic_id: number
  title: string
  status: string
  focus_keyphrase: string
}

export function useBlogTopics(scope: ArticleScope, mediumFilter: Ref<number>) {
  const { request } = useApiClient()
  const topics = ref<BlogTopic[]>([])
  const topicView = ref<'pending' | 'articles'>('pending')
  const topicPage = ref(1)
  const topicTotal = ref(0)
  const topicPageSize = 100
  const topicsLoading = ref(false)
  const topicsError = ref('')
  let version = 0

  async function loadTopics(page = topicPage.value): Promise<void> {
    const current = ++version
    topicsLoading.value = true
    topicsError.value = ''
    try {
      const result = await request<{ items: BlogTopic[], meta: PaginationMeta }>(
        '/api/v1/editorial/blog-topics',
        {
          query: {
            scope,
            view: topicView.value,
            medium_id: scope === 'medium' && mediumFilter.value > 0 ? mediumFilter.value : undefined,
            page,
            page_size: topicPageSize,
          },
        },
      )
      if (current !== version) return
      const lastPage = Math.max(1, result.meta.total_pages)
      if (page > lastPage) return loadTopics(lastPage)
      topics.value = result.items
      topicPage.value = page
      topicTotal.value = result.meta.total_items
    }
    catch (error) {
      if (current === version) topicsError.value = extractErrorMessage(error, 'Could not load blog topics.')
    }
    finally {
      if (current === version) topicsLoading.value = false
    }
  }

  watch([topicView, mediumFilter], () => {
    topics.value = []
    topicTotal.value = 0
    void loadTopics(1)
  })

  function syncTopicArticle(article: BlogArticle) {
    const topic = topics.value.find(item => item.id === article.topic_id && item.website_id === article.website_id)
    if (!topic) return
    const statusChanged = topic.article_status !== article.status
    topic.article_id = article.id
    topic.article_title = article.title
    topic.article_status = article.status
    topic.focus_keyphrase = article.focus_keyphrase
    if (statusChanged && topicView.value === 'pending') void loadTopics()
  }

  async function articleIdForTopic(topic: BlogTopic) {
    if (topic.article_id) return topic.article_id
    if (topic.status !== 'approved') return null
    const created = await request<BlogArticle>(
      `/api/v1/editorial/websites/${topic.website_id}/topics/${topic.id}/article`,
      { method: 'POST' },
    )
    syncTopicArticle(created)
    return created.id
  }

  return {
    topics, topicView, topicPage, topicPageSize, topicTotal, topicsLoading, topicsError,
    loadTopics, syncTopicArticle, articleIdForTopic,
  }
}
