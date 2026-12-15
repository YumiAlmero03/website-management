import type { BacklinkIndexingItem, MediumBacklinkAvailabilityResponse } from '~/types/api'
import type {
  ManualPostingTask,
  ManualPostingTaskInput,
  Medium,
  MediumCategory,
  MediumInput,
  MediumLimits,
  MediumPlatform,
  MediumPostingTargets,
  MediumPostType,
  MediumPublishedList,
  PublishedSourceKind,
  TelegraphMediumConfig,
} from '~/types/mediums'

type MediumQuery = {
  category?: MediumCategory
  search?: string
  website_id?: number
  include_archived?: boolean
  is_active?: boolean
}

export type MediumPublishedQuery = {
  medium_id?: number
  category?: MediumCategory
  source_kind?: PublishedSourceKind
  website_id?: number
  post_type?: MediumPostType
  search?: string
  page?: number
  page_size?: number
}

const root = '/api/v1/mediums'

export function useMediumsApi() {
  const { request } = useApiClient()
  const path = (id: number) => `${root}/${id}`
  const manualPath = `${root}/manual-tasks`

  return {
    list: (query: MediumQuery = {}) => request<{ items: Medium[] }>(root, { query }),
    platforms: () => request<{ items: MediumPlatform[] }>(`${root}/platforms`),
    createPlatform: (body: { category: MediumCategory; key: string; name: string; is_active: boolean }) =>
      request<MediumPlatform>(`${root}/platforms`, { method: 'POST', body }),
    savePlatform: (id: number, body: { name?: string; is_active?: boolean }) =>
      request<MediumPlatform>(`${root}/platforms/${id}`, { method: 'PATCH', body }),
    save: (id: number | null, body: Partial<MediumInput>) =>
      request<Medium>(id === null ? root : path(id), { method: id === null ? 'POST' : 'PATCH', body }),
    saveTelegraph: (id: number, body: TelegraphMediumConfig) =>
      request<Medium>(`${path(id)}/telegraph`, { method: 'PUT', body: { ...body } }),
    createTelegraphAccount: (id: number) =>
      request<Medium>(`${path(id)}/telegraph/create-account`, { method: 'POST' }),
    testTelegraph: (id: number) =>
      request<Medium>(`${path(id)}/telegraph/test`, { method: 'POST' }),
    archive: (id: number) => request<Medium>(`${path(id)}/archive`, { method: 'POST' }),
    setAssignment: (id: number, websiteId: number, assigned: boolean) =>
      request<Medium>(`${path(id)}/websites/${websiteId}`, { method: assigned ? 'PUT' : 'DELETE' }),
    attachSocialProfile: (id: number, websiteId: number, profileId: number | null = null) =>
      request<Medium>(`${path(id)}/websites/${websiteId}/social-profile`, {
        method: 'POST',
        body: { profile_id: profileId },
      }),
    targets: (id: number, date?: string, websiteId?: number) =>
      request<MediumPostingTargets>(`${path(id)}/posting-targets`, { query: { date, website_id: websiteId } }),
    saveAllocation: (id: number, websiteId: number, body: MediumLimits) =>
      request<Medium>(`${path(id)}/websites/${websiteId}/allocation`, { method: 'PUT', body: { ...body } }),
    manualTasks: (query: { website_id?: number; status?: string } = {}, mediumId?: number) =>
      request<{ items: ManualPostingTask[] }>(mediumId ? `${path(mediumId)}/manual-tasks` : manualPath, { query }),
    createManualTask: (mediumId: number, body: ManualPostingTaskInput) =>
      request<ManualPostingTask>(`${path(mediumId)}/manual-tasks`, { method: 'POST', body: { ...body } }),
    completeManualTask: (taskId: number, publishedUrl: string | null) =>
      request<ManualPostingTask>(`${manualPath}/${taskId}/complete`, {
        method: 'POST',
        body: { published_url: publishedUrl },
      }),
    cancelManualTask: (taskId: number) =>
      request<ManualPostingTask>(`${manualPath}/${taskId}/cancel`, { method: 'POST' }),
    listPublished: (query: MediumPublishedQuery = {}, mediumId?: number) =>
      request<MediumPublishedList>(mediumId ? `${path(mediumId)}/published` : `${root}/published`, { query }),
    backlinkAvailability: (mediumId: number) =>
      request<MediumBacklinkAvailabilityResponse>(`${path(mediumId)}/backlink-availability`),
    addBacklink: (mediumId: number, body: { website_id: number; url: string }) =>
      request<BacklinkIndexingItem>(`${path(mediumId)}/backlinks`, { method: 'POST', body }),
  }
}
