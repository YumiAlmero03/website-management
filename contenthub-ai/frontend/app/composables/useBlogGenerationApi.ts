import type { AutomationJob } from '~/types/automation'
import type {
  BlogBatchApproval,
  BlogCategory,
  BlogCategoryCreateInput,
  BlogCategoryDiscoveryResult,
  BlogCategoryUpdateInput,
  BlogGenerationSettings,
  BlogGenerationWeek,
  BlogPublishingProfile,
} from '~/types/blogGeneration'

export function useBlogGenerationApi() {
  const { request } = useApiClient()
  const settingsPath = (websiteId: number) => `/api/v1/blog-generation/${websiteId}/settings`
  const categoriesPath = (websiteId: number) => `/api/v1/blog-generation/${websiteId}/categories`
  const weekPath = (websiteId: number, monday: string) =>
    `/api/v1/blog-generation/${websiteId}/weeks/${monday}`

  return {
    getSettings: (websiteId: number) => request<BlogGenerationSettings>(settingsPath(websiteId)),
    getPublishingProfiles: (websiteId: number) => request<BlogPublishingProfile[]>(
      `/api/v1/editorial/websites/${websiteId}/publishing-profiles`,
    ),
    saveSettings: (websiteId: number, settings: Omit<BlogGenerationSettings, 'timezone'>) =>
      request<BlogGenerationSettings>(settingsPath(websiteId), { method: 'PUT', body: settings }),

    listCategories: (websiteId: number) => request<BlogCategory[]>(categoriesPath(websiteId)),
    createCategory: (websiteId: number, payload: BlogCategoryCreateInput) =>
      request<BlogCategory>(categoriesPath(websiteId), { method: 'POST', body: { ...payload } }),
    updateCategory: (websiteId: number, categoryId: number, payload: BlogCategoryUpdateInput) =>
      request<BlogCategory>(`${categoriesPath(websiteId)}/${categoryId}`, {
        method: 'PATCH',
        body: { ...payload },
      }),
    deleteCategory: (websiteId: number, categoryId: number) =>
      request<void>(`${categoriesPath(websiteId)}/${categoryId}`, { method: 'DELETE' }),
    discoverCategories: (websiteId: number) =>
      request<BlogCategoryDiscoveryResult>(`${categoriesPath(websiteId)}/discover`, {
        method: 'POST',
      }),

    getWeek: (websiteId: number, monday: string, categoryId?: number | null) =>
      request<BlogGenerationWeek>(weekPath(websiteId, monday), {
        query: categoryId ? { category_id: categoryId } : undefined,
      }),
    generateWeek: (websiteId: number, monday: string) =>
      request<Pick<AutomationJob, 'id' | 'status'>>(
        `${weekPath(websiteId, monday)}/generate`, { method: 'POST' },
      ),
    approveWeek: (websiteId: number, monday: string) =>
      request<BlogBatchApproval>(`${weekPath(websiteId, monday)}/approve-all`, { method: 'POST' }),
  }
}
