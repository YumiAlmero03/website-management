import type {
  AdminTask,
  AdminTaskCreateInput,
  AdminTaskListResponse,
  AdminTaskStatsResponse,
  AdminTaskSyncResponse,
  AdminTaskUpdateInput,
  TaskCategory,
  TaskPriority,
  TaskSource,
} from '~/types/tasks'

export interface AdminTaskListQuery {
  sync?: boolean
  website_id?: number | null
  source?: TaskSource | null
  category?: TaskCategory | null
  priority?: TaskPriority | null
  search?: string | null
}

export function useTasksApi() {
  const { request } = useApiClient()

  return {
    list: (params: AdminTaskListQuery = {}) => {
      const query: Record<string, string | number | boolean> = {}
      if (params.sync !== undefined) query.sync = params.sync
      if (params.website_id !== undefined && params.website_id !== null) query.website_id = params.website_id
      if (params.source) query.source = params.source
      if (params.category) query.category = params.category
      if (params.priority) query.priority = params.priority
      if (params.search && params.search.trim()) query.search = params.search.trim()
      return request<AdminTaskListResponse>('/api/v1/tasks', { query })
    },
    stats: (sync = false) =>
      request<AdminTaskStatsResponse>('/api/v1/tasks/stats', { query: sync ? { sync: true } : undefined }),
    sync: () =>
      request<AdminTaskSyncResponse>('/api/v1/tasks/sync', { method: 'POST' }),
    create: (payload: AdminTaskCreateInput) =>
      request<AdminTask>('/api/v1/tasks', {
        method: 'POST',
        body: { ...payload },
      }),
    update: (taskId: number, payload: AdminTaskUpdateInput) =>
      request<AdminTask>(`/api/v1/tasks/${taskId}`, {
        method: 'PATCH',
        body: { ...payload },
      }),
    remove: (taskId: number) =>
      request<void>(`/api/v1/tasks/${taskId}`, { method: 'DELETE' }),
  }
}
