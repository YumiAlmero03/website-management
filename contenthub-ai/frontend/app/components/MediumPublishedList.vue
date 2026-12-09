<script setup lang="ts">
import { Copy, ExternalLink, FileText, RefreshCw } from 'lucide-vue-next'
import type {
  Medium,
  MediumCategory,
  MediumPostType,
  MediumPublishedItem,
  PublishedSourceKind,
} from '~/types/mediums'
import { extractErrorMessage, formatDateTime } from '~/utils/format'
import {
  formatPublishedVerification,
  formatPublishedWebsiteLabel,
  mediumCategories,
  mediumPostTypes,
  publicHttpLink,
  publishedSourceKindLabels,
} from '~/utils/mediums'

const props = withDefaults(defineProps<{
  medium?: Medium | null
  mediums?: Medium[]
  initialCategory?: MediumCategory | 'all'
  initialMediumId?: number | null
  initialWebsiteId?: number | null
  pageSize?: number
}>(), {
  medium: null,
  mediums: () => [],
  initialCategory: 'all',
  initialMediumId: null,
  initialWebsiteId: null,
  pageSize: 25,
})

const api = useMediumsApi()
const uiStore = useUiStore()
const toast = useToast()

const items = ref<MediumPublishedItem[]>([])
const total = ref(0)
const page = ref(1)
const totalPages = ref(0)
const loading = ref(false)
const errorMessage = ref('')

const search = ref('')
const appliedSearch = ref('')
const selectedMediumId = ref<number | null>(props.medium?.id ?? props.initialMediumId ?? null)
const categoryFilter = ref<MediumCategory | 'all'>(props.initialCategory ?? 'all')
const sourceKindFilter = ref<PublishedSourceKind | 'all'>('all')
const postTypeFilter = ref<MediumPostType | 'all'>('all')
const websiteFilter = ref<number | null>(props.initialWebsiteId ?? null)

let loadVersion = 0

const scopedMediumId = computed(() => props.medium?.id ?? null)

const filteredMediumOptions = computed(() => {
  if (categoryFilter.value === 'all') return props.mediums
  return props.mediums.filter(item => item.category === categoryFilter.value)
})

const rangeSummary = computed(() => {
  if (!total.value) return '0 published items'
  const start = (page.value - 1) * props.pageSize + 1
  const end = Math.min(total.value, page.value * props.pageSize)
  return `Showing ${start}–${end} of ${total.value} published ${total.value === 1 ? 'item' : 'items'}`
})

async function load() {
  const version = ++loadVersion
  loading.value = true
  errorMessage.value = ''
  try {
    const query = {
      medium_id: scopedMediumId.value ? undefined : (selectedMediumId.value ?? undefined),
      category: scopedMediumId.value || categoryFilter.value === 'all' ? undefined : categoryFilter.value,
      source_kind: sourceKindFilter.value === 'all' ? undefined : sourceKindFilter.value,
      website_id: websiteFilter.value ?? undefined,
      post_type: postTypeFilter.value === 'all' ? undefined : postTypeFilter.value,
      search: appliedSearch.value || undefined,
      page: page.value,
      page_size: props.pageSize,
    }
    const response = await api.listPublished(query, scopedMediumId.value ?? undefined)
    if (version !== loadVersion) return
    items.value = response.items
    total.value = response.total
    totalPages.value = response.total_pages
  }
  catch (err) {
    if (version === loadVersion) {
      errorMessage.value = extractErrorMessage(err, 'Could not load published articles and posts.')
    }
  }
  finally {
    if (version === loadVersion) loading.value = false
  }
}

function submitSearch() {
  page.value = 1
  appliedSearch.value = search.value.trim()
}

function resetFilters() {
  search.value = ''
  appliedSearch.value = ''
  if (!scopedMediumId.value) {
    selectedMediumId.value = null
    categoryFilter.value = 'all'
  }
  sourceKindFilter.value = 'all'
  postTypeFilter.value = 'all'
  websiteFilter.value = null
  page.value = 1
}

async function copyUrl(url: string) {
  try {
    await navigator.clipboard.writeText(url)
    toast.add({ title: 'Published URL copied', color: 'success' })
  }
  catch {
    toast.add({ title: 'Could not copy URL', color: 'error' })
  }
}

function editorLinkLabel(item: MediumPublishedItem): string {
  if (item.source_kind === 'article') return 'Open article'
  if (item.source_kind === 'social_post') return 'Open post'
  return 'Open'
}

watch(
  () => props.medium?.id,
  (nextId) => {
    selectedMediumId.value = nextId ?? null
    page.value = 1
    void load()
  },
)

watch(categoryFilter, () => {
  if (
    selectedMediumId.value
    && categoryFilter.value !== 'all'
    && !filteredMediumOptions.value.some(item => item.id === selectedMediumId.value)
  ) {
    selectedMediumId.value = null
  }
})

watch(
  [selectedMediumId, categoryFilter, sourceKindFilter, postTypeFilter, websiteFilter, appliedSearch],
  () => {
    if (page.value !== 1) {
      page.value = 1
      return
    }
    void load()
  },
)

watch(page, () => {
  void load()
})

onMounted(() => {
  if (!uiStore.filtersLoaded) void uiStore.refreshGlobalSelectors()
  void load()
})
</script>

<template>
  <section class="space-y-4">
    <form class="flex flex-wrap items-end gap-2" @submit.prevent="submitSearch">
      <label class="min-w-48 flex-1 space-y-1 text-xs">
        <span class="text-muted">Search published items</span>
        <UInput
          v-model="search"
          type="search"
          maxlength="160"
          placeholder="Title, excerpt, or published URL"
          class="w-full"
        />
      </label>

      <label v-if="!scopedMediumId" class="space-y-1 text-xs">
        <span class="text-muted">Category</span>
        <select
          v-model="categoryFilter"
          class="block h-8 rounded-md border border-default bg-default px-2 text-xs"
        >
          <option value="all">All categories</option>
          <option v-for="(label, key) in mediumCategories" :key="key" :value="key">
            {{ label }}
          </option>
        </select>
      </label>

      <label v-if="!scopedMediumId && filteredMediumOptions.length" class="space-y-1 text-xs">
        <span class="text-muted">Medium</span>
        <select
          v-model="selectedMediumId"
          class="block h-8 max-w-52 rounded-md border border-default bg-default px-2 text-xs"
        >
          <option :value="null">All mediums</option>
          <option v-for="item in filteredMediumOptions" :key="item.id" :value="item.id">
            {{ item.account_name }} ({{ item.platform_name }})
          </option>
        </select>
      </label>

      <label v-if="!scopedMediumId" class="space-y-1 text-xs">
        <span class="text-muted">Content</span>
        <select
          v-model="sourceKindFilter"
          class="block h-8 rounded-md border border-default bg-default px-2 text-xs"
        >
          <option value="all">Articles &amp; Posts</option>
          <option value="article">Articles</option>
          <option value="social_post">Social posts</option>
          <option value="manual_task">Manual posts</option>
        </select>
      </label>

      <label class="space-y-1 text-xs">
        <span class="text-muted">Post type</span>
        <select
          v-model="postTypeFilter"
          class="block h-8 rounded-md border border-default bg-default px-2 text-xs"
        >
          <option value="all">All types</option>
          <option v-for="(label, key) in mediumPostTypes" :key="key" :value="key">
            {{ label }}
          </option>
        </select>
      </label>

      <label class="space-y-1 text-xs">
        <span class="text-muted">Website</span>
        <select
          v-model="websiteFilter"
          class="block h-8 max-w-44 rounded-md border border-default bg-default px-2 text-xs"
        >
          <option :value="null">All websites</option>
          <option v-for="site in uiStore.websitesCatalog" :key="site.id" :value="site.id">
            {{ site.name }}
          </option>
        </select>
      </label>

      <UButton type="submit" color="neutral" variant="outline" size="sm">
        Search
      </UButton>
      <UButton
        type="button"
        color="neutral"
        variant="ghost"
        size="sm"
        aria-label="Refresh published list"
        @click="load"
      >
        <RefreshCw class="h-4 w-4" />
      </UButton>
    </form>

    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
      <span>{{ rangeSummary }}</span>
      <button
        v-if="appliedSearch || postTypeFilter !== 'all' || websiteFilter !== null || sourceKindFilter !== 'all' || (!scopedMediumId && (selectedMediumId !== null || categoryFilter !== 'all'))"
        type="button"
        class="text-primary underline-offset-2 hover:underline"
        @click="resetFilters"
      >
        Reset filters
      </button>
    </div>

    <AppErrorState
      v-if="errorMessage"
      title="Published items unavailable"
      :message="errorMessage"
      retryable
      @retry="load"
    />
    <USkeleton v-else-if="loading" class="h-48 w-full" />
    <AppEmptyState
      v-else-if="!items.length"
      title="No published articles or posts yet"
      :description="medium ? `No published items have been recorded for ${medium.account_name} yet.` : 'Publish an article, social post, or completed manual task to see it listed here.'"
    />
    <div v-else class="overflow-x-auto rounded-lg border border-default bg-default">
      <table class="min-w-full divide-y divide-default text-left text-xs">
        <thead class="bg-slate-50/70 text-muted dark:bg-slate-900/50">
          <tr>
            <th scope="col" class="px-3.5 py-2.5 font-medium">Article / Post</th>
            <th v-if="!scopedMediumId" scope="col" class="px-3.5 py-2.5 font-medium">Medium</th>
            <th scope="col" class="px-3.5 py-2.5 font-medium">Type &amp; Website</th>
            <th scope="col" class="px-3.5 py-2.5 font-medium">Status</th>
            <th scope="col" class="px-3.5 py-2.5 font-medium whitespace-nowrap">Published</th>
            <th scope="col" class="px-3.5 py-2.5 font-medium text-right">Actions</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-default align-top">
          <tr
            v-for="item in items"
            :key="item.id"
            class="transition-colors hover:bg-slate-50/60 dark:hover:bg-slate-900/30"
          >
            <td class="max-w-md px-3.5 py-3">
              <div class="flex flex-wrap items-center gap-1.5">
                <UBadge
                  :color="item.source_kind === 'article' ? 'primary' : item.source_kind === 'social_post' ? 'info' : 'warning'"
                  variant="subtle"
                  size="xs"
                >
                  {{ publishedSourceKindLabels[item.source_kind] }}
                </UBadge>
                <span class="font-medium text-default break-words">{{ item.title }}</span>
              </div>
              <p v-if="item.excerpt && item.excerpt !== item.title" class="mt-1 line-clamp-2 text-muted break-words">
                {{ item.excerpt }}
              </p>
              <a
                v-if="publicHttpLink(item.published_url)"
                :href="publicHttpLink(item.published_url)"
                target="_blank"
                rel="noopener noreferrer"
                class="mt-1 inline-flex max-w-full items-center gap-1 break-all text-[11px] text-primary hover:underline"
              >
                <span class="truncate">{{ item.published_url }}</span>
                <ExternalLink class="h-3 w-3 shrink-0" />
              </a>
              <p v-if="item.post_type === 'backlink_post' && publicHttpLink(item.target_url)" class="mt-1 text-[11px] text-muted break-all">
                Target:
                <a
                  :href="publicHttpLink(item.target_url)"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="text-default/80 underline-offset-2 hover:underline"
                >
                  {{ item.target_url }}
                </a>
              </p>
            </td>

            <td v-if="!scopedMediumId" class="px-3.5 py-3 whitespace-nowrap">
              <div class="font-medium text-default">{{ item.medium_name }}</div>
              <div class="mt-0.5 text-muted">
                {{ item.platform_name }} · {{ mediumCategories[item.medium_category] }}
              </div>
            </td>

            <td class="px-3.5 py-3 whitespace-nowrap">
              <UBadge
                :color="item.post_type === 'backlink_post' ? 'primary' : 'neutral'"
                variant="soft"
                size="xs"
              >
                {{ item.post_type === 'backlink_post' ? 'Backlink' : 'Random' }}
              </UBadge>
              <div class="mt-1 text-muted">
                {{ formatPublishedWebsiteLabel(item) }}
              </div>
            </td>

            <td class="px-3.5 py-3 whitespace-nowrap">
              <UBadge
                :color="formatPublishedVerification(item).color"
                variant="soft"
                size="xs"
              >
                {{ formatPublishedVerification(item).label }}
              </UBadge>
            </td>

            <td class="px-3.5 py-3 whitespace-nowrap text-muted">
              {{ item.published_at ? formatDateTime(item.published_at) : '—' }}
            </td>

            <td class="px-3.5 py-3 text-right whitespace-nowrap">
              <div class="inline-flex flex-wrap items-center justify-end gap-1">
                <UButton
                  v-if="publicHttpLink(item.published_url)"
                  :to="publicHttpLink(item.published_url)"
                  target="_blank"
                  rel="noopener noreferrer"
                  size="xs"
                  color="primary"
                  variant="soft"
                >
                  <ExternalLink class="h-3.5 w-3.5" />
                  Live
                </UButton>
                <UButton
                  v-if="publicHttpLink(item.published_url)"
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  aria-label="Copy published URL"
                  @click="copyUrl(item.published_url!)"
                >
                  <Copy class="h-3.5 w-3.5" />
                </UButton>
                <UButton
                  v-if="item.editor_path"
                  :to="item.editor_path"
                  size="xs"
                  color="neutral"
                  variant="outline"
                >
                  <FileText class="h-3.5 w-3.5" />
                  {{ editorLinkLabel(item) }}
                </UButton>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div
      v-if="totalPages > 1"
      class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted"
    >
      <span>Page {{ page }} of {{ totalPages }}</span>
      <div class="flex gap-1.5">
        <UButton
          size="xs"
          color="neutral"
          variant="outline"
          :disabled="page <= 1 || loading"
          @click="page = Math.max(1, page - 1)"
        >
          Previous
        </UButton>
        <UButton
          size="xs"
          color="neutral"
          variant="outline"
          :disabled="page >= totalPages || loading"
          @click="page = Math.min(totalPages, page + 1)"
        >
          Next
        </UButton>
      </div>
    </div>
  </section>
</template>
