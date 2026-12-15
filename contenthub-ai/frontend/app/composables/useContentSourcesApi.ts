import type { AutomationJob } from '~/types/automation'
import type {
  ContentSource,
  ContentSourceInput,
  ContentSourceItem,
  ManualReferenceInput,
  SportsScheduleItem,
  SportsScheduleInput,
} from '~/types/contentSources'

const root = '/api/v1/content-sources'

export function useContentSourcesApi() {
  const { request } = useApiClient()
  const path = (id: number) => `${root}/${id}`

  return {
    list: (query: { website_id?: number; include_archived?: boolean } = {}) =>
      request<ContentSource[]>(root, { query }),
    get: (id: number) => request<ContentSource>(path(id)),
    save: (id: number | null, body: Partial<ContentSourceInput>) =>
      request<ContentSource>(id === null ? root : path(id), { method: id === null ? 'POST' : 'PATCH', body }),
    archive: (id: number) => request<ContentSource>(`${path(id)}/archive`, { method: 'POST' }),
    restore: (id: number) => request<ContentSource>(`${path(id)}/restore`, { method: 'POST' }),
    refresh: (id: number, websiteId?: number) =>
      request<AutomationJob>(`${path(id)}/refresh`, { method: 'POST', body: websiteId ? { website_id: websiteId } : {} }),
    items: (id: number) => request<ContentSourceItem[]>(`${path(id)}/items`, { query: { limit: 200 } }),
    sports: (id: number) => request<SportsScheduleItem[]>(`${path(id)}/sports`, { query: { limit: 200 } }),
    addMatch: (id: number, body: SportsScheduleInput) =>
      request<SportsScheduleItem>(`${path(id)}/sports/manual`, { method: 'POST', body: { ...body } }),
    addReference: (id: number, body: ManualReferenceInput) =>
      request<ContentSourceItem>(`${path(id)}/items/manual`, { method: 'POST', body: { ...body } }),
  }
}
