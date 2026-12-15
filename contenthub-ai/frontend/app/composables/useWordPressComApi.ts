import type {
  WordPressComAppSettingsInput,
  WordPressComConnection,
  WordPressComGlobalConfig,
  WordPressComPost,
  WordPressTaxonomyTerm,
} from '~/types/wordpressCom'

export function useWordPressComApi() {
  const { request } = useApiClient()
  const mediumPath = (mediumId: number) =>
    `/api/v1/editorial/wordpress-com/mediums/${mediumId}`

  return {
    config: () =>
      request<WordPressComGlobalConfig>('/api/v1/editorial/wordpress-com/config'),
    status: (mediumId: number) =>
      request<WordPressComConnection>(mediumPath(mediumId)),
    saveSettings: (mediumId: number, payload: WordPressComAppSettingsInput) =>
      request<WordPressComConnection>(`${mediumPath(mediumId)}/settings`, {
        method: 'PUT',
        body: { ...payload },
      }),
    connect: (mediumId: number, websiteId: number, requestGlobalScope = false) =>
      request<{ authorization_url: string }>(`${mediumPath(mediumId)}/connect`, {
        method: 'POST',
        body: {
          website_id: websiteId,
          ...(requestGlobalScope ? { request_global_scope: true } : {}),
        },
      }),
    completeCallback: (payload: { state: string; code?: string | null; error?: string | null }) =>
      request<WordPressComConnection>('/api/v1/editorial/wordpress-com/callback/complete', {
        method: 'POST',
        body: payload,
      }),
    test: (mediumId: number) =>
      request<WordPressComConnection>(`${mediumPath(mediumId)}/test`, { method: 'POST' }),
    disconnect: (mediumId: number) =>
      request<WordPressComConnection>(mediumPath(mediumId), { method: 'DELETE' }),
    taxonomy: (mediumId: number, type: 'categories' | 'tags') =>
      request<WordPressTaxonomyTerm[]>(`${mediumPath(mediumId)}/taxonomy/${type}`),
    posts: (mediumId: number, status?: string) =>
      request<WordPressComPost[]>(`${mediumPath(mediumId)}/posts`, {
        query: status ? { post_status: status } : undefined,
      }),
    cancelPost: (mediumId: number, postId: number) =>
      request<WordPressComPost>(`${mediumPath(mediumId)}/posts/${postId}/cancel`, {
        method: 'POST',
      }),
    reschedulePost: (mediumId: number, postId: number, scheduledAt: string) =>
      request<WordPressComPost>(`${mediumPath(mediumId)}/posts/${postId}/reschedule`, {
        method: 'POST',
        body: { scheduled_at: scheduledAt },
      }),
    uploadMedia: (mediumId: number, file: File) => {
      const body = new FormData()
      body.append('file', file)
      return request<{ id: number; url: string | null }>(`${mediumPath(mediumId)}/media`, {
        method: 'POST',
        body,
      })
    },
    saveDefaults: (mediumId: number, categories: number[], tags: number[]) =>
      request<WordPressComConnection>(`${mediumPath(mediumId)}/defaults`, {
        method: 'PUT',
        body: { categories, tags },
      }),
    updatePost: (
      mediumId: number,
      postId: number,
      payload: {
        title?: string
        content?: string
        excerpt?: string
        slug?: string
        categories?: number[]
        tags?: number[]
        featured_media?: number
        status?: 'draft' | 'publish' | 'future'
      },
    ) =>
      request<WordPressComPost>(`${mediumPath(mediumId)}/posts/${postId}`, {
        method: 'PUT',
        body: payload,
      }),
    reconcilePublication: <T = Record<string, unknown>>(recordId: number) =>
      request<T>(`/api/v1/editorial/wordpress-com/publications/${recordId}/reconcile`, {
        method: 'POST',
      }),
  }
}
