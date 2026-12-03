<script setup lang="ts">
import { ExternalLink, Plus, RefreshCw } from 'lucide-vue-next'
import type { ContentSource, ContentSourceInput, ContentSourceType } from '~/types/contentSources'
import type { Medium } from '~/types/mediums'
import { sourceTypes, sourceUsageModes } from '~/utils/contentSources'
import { extractErrorMessage, formatDateTime, humanizeCategory } from '~/utils/format'
import { publicHttpLink } from '~/utils/mediums'

const api = useContentSourcesApi()
const mediumApi = useMediumsApi()
const sites = useUiStore()
const toast = useToast()
const sources = ref<ContentSource[]>([])
const mediums = ref<Medium[]>([])
const search = ref('')
const type = ref<ContentSourceType | ''>('')
const website = ref<number | null>(null)
const status = ref<'all' | 'active' | 'disabled' | 'archived'>('all')
const loading = ref(false)
const error = ref('')
const editorOpen = ref(false)
const itemsOpen = ref(false)
const archiveOpen = ref(false)
const refreshOpen = ref(false)
const editing = ref<ContentSource | null>(null)
const selected = ref<ContentSource | null>(null)
const archiveTarget = ref<ContentSource | null>(null)
const refreshWebsiteId = ref<number | null>(null)
const saving = ref(false)
const actionError = ref('')
let version = 0

const visible = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  return sources.value.filter(source =>
    (!type.value || source.source_type === type.value)
    && (status.value === 'archived' ? source.archived_at : !source.archived_at)
    && (status.value !== 'active' || source.is_active)
    && (status.value !== 'disabled' || !source.is_active)
    && (!keyword || [source.name, source.source_url, sourceTypes[source.source_type]]
      .some(value => value?.toLowerCase().includes(keyword))),
  )
})

function siteName(id: number) {
  return sites.websitesCatalog.find(site => site.id === id)?.name ?? `Website #${id}`
}

function mediumName(id: number) {
  return mediums.value.find(medium => medium.id === id)?.account_name ?? `Medium #${id}`
}

async function load() {
  const current = ++version
  loading.value = true
  error.value = ''
  try {
    const response = await api.list({ website_id: website.value ?? undefined, include_archived: status.value === 'archived' })
    if (current === version) sources.value = response
  }
  catch (err) {
    if (current === version) error.value = extractErrorMessage(err, 'Could not load content sources.')
  }
  finally {
    if (current === version) loading.value = false
  }
}

async function loadMediums() {
  try {
    mediums.value = (await mediumApi.list({ include_archived: true })).items
  }
  catch (err) {
    toast.add({ title: 'Could not load assigned mediums', description: extractErrorMessage(err), color: 'error' })
  }
}

function openEditor(source: ContentSource | null = null) {
  editing.value = source
  actionError.value = ''
  editorOpen.value = true
}

async function saveSource(input: ContentSourceInput) {
  saving.value = true
  actionError.value = ''
  try {
    await api.save(editing.value?.id ?? null, input)
    editorOpen.value = false
    await load()
    toast.add({ title: 'Content source saved', color: 'success' })
  }
  catch (err) {
    actionError.value = extractErrorMessage(err, 'Could not save the content source.')
  }
  finally {
    saving.value = false
  }
}

async function updateStatus(source: ContentSource, action: 'toggle' | 'archive' | 'restore') {
  saving.value = true
  try {
    if (action === 'archive') {
      await api.archive(source.id)
      archiveOpen.value = false
    }
    else if (action === 'restore') await api.restore(source.id)
    else await api.save(source.id, { is_active: !source.is_active })
    await load()
  }
  catch (err) {
    toast.add({ title: 'Content source was not updated', description: extractErrorMessage(err), color: 'error' })
  }
  finally {
    saving.value = false
  }
}

function openRefresh(source: ContentSource) {
  selected.value = source
  refreshWebsiteId.value = website.value !== null && source.website_ids.includes(website.value)
    ? website.value
    : source.website_ids[0] ?? null
  actionError.value = ''
  refreshOpen.value = true
}

async function refreshSources() {
  if (!selected.value || refreshWebsiteId.value === null) return
  saving.value = true
  actionError.value = ''
  try {
    const job = await api.refresh(selected.value.id, refreshWebsiteId.value)
    if (job.status === 'blocked' || job.status === 'failed') {
      actionError.value = job.dependency_reason || job.error || `Job #${job.id} is ${job.status}. Open Automation for details.`
      return
    }
    refreshOpen.value = false
    toast.add({ title: `Source refresh job #${job.id} requested`, color: 'success' })
  }
  catch (err) {
    actionError.value = extractErrorMessage(err, 'Could not request a refresh.')
  }
  finally {
    saving.value = false
  }
}

watch([website, status], () => void load())
onMounted(() => {
  void load()
  void loadMediums()
  if (!sites.filtersLoaded) void sites.refreshGlobalSelectors()
})
</script>

<template>
  <div class="space-y-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold">Content Sources</h1>
        <p class="mt-1 text-sm text-muted">Register sources for random content, reference links, and verified match schedules.</p>
      </div>
      <div class="flex gap-2">
        <UButton to="/automation" size="sm" color="neutral" variant="outline">View retrieval jobs</UButton>
        <UButton size="sm" @click="openEditor()"><Plus class="h-4 w-4" /> Add source</UButton>
      </div>
    </header>

    <div class="flex flex-wrap items-end gap-2 border-b border-default pb-3">
      <label class="min-w-44 flex-1 space-y-1 text-xs">
        <span>Search sources</span>
        <UInput v-model="search" type="search" placeholder="Name, type, or URL" class="w-full" />
      </label>
      <label class="space-y-1 text-xs">
        <span>Source type</span>
        <select v-model="type" class="block h-8 rounded-md border border-default bg-default px-2">
          <option value="">All types</option>
          <option v-for="(label, value) in sourceTypes" :key="value" :value="value">{{ label }}</option>
        </select>
      </label>
      <label class="space-y-1 text-xs">
        <span>Website</span>
        <select v-model="website" class="block h-8 rounded-md border border-default bg-default px-2">
          <option :value="null">All websites</option>
          <option v-for="site in sites.websitesCatalog" :key="site.id" :value="site.id">{{ site.name }}</option>
        </select>
      </label>
      <label class="space-y-1 text-xs">
        <span>Status</span>
        <select v-model="status" class="block h-8 rounded-md border border-default bg-default px-2">
          <option value="all">All active and disabled</option>
          <option value="active">Active</option>
          <option value="disabled">Disabled</option>
          <option value="archived">Archived</option>
        </select>
      </label>
      <UButton size="sm" color="neutral" variant="ghost" aria-label="Refresh content source list" @click="load"><RefreshCw class="h-4 w-4" /></UButton>
    </div>

    <AppErrorState v-if="error" title="Content sources unavailable" :message="error" retryable @retry="load" />
    <USkeleton v-else-if="loading" class="h-48 w-full" />
    <AppEmptyState v-else-if="!visible.length" title="No matching sources" description="Add a content source or change your filters." />
    <ul v-else class="grid gap-3 lg:grid-cols-2 xl:grid-cols-3">
      <li v-for="source in visible" :key="source.id" class="flex flex-col gap-3 rounded-lg border border-default bg-default p-4">
        <div>
          <div class="flex flex-wrap gap-1.5">
            <h2 class="break-words text-sm font-semibold">{{ source.name }}</h2>
            <UBadge :color="source.is_active && !source.archived_at ? 'success' : 'neutral'" variant="soft" size="sm">
              {{ source.archived_at ? 'Archived' : source.is_active ? 'Active' : 'Disabled' }}
            </UBadge>
          </div>
          <p class="mt-1 text-xs text-muted">{{ sourceTypes[source.source_type] }} · Every {{ source.refresh_interval_minutes }} minutes</p>
          <a v-if="publicHttpLink(source.source_url)" :href="publicHttpLink(source.source_url)" target="_blank" rel="noopener noreferrer" class="mt-1 inline-flex items-center gap-1 text-xs text-primary">
            Open source <ExternalLink class="h-3 w-3" />
          </a>
        </div>
        <div class="flex flex-wrap gap-1">
          <UBadge v-for="mode in source.usage_modes" :key="mode" color="neutral" variant="outline" size="sm">{{ sourceUsageModes[mode] }}</UBadge>
        </div>
        <p class="text-xs text-muted">{{ source.website_ids.map(siteName).join(', ') || 'No websites assigned' }}</p>
        <p v-if="source.medium_ids.length" class="text-xs text-muted">{{ source.medium_ids.map(mediumName).join(', ') }}</p>
        <dl class="space-y-1 rounded-md border border-default p-2.5 text-xs">
          <div class="flex justify-between gap-2"><dt class="text-muted">Retrieval</dt><dd>{{ humanizeCategory(source.retrieval_status) }}</dd></div>
          <div class="flex justify-between gap-2"><dt class="text-muted">Last checked</dt><dd>{{ formatDateTime(source.last_checked_at) }}</dd></div>
          <div class="flex justify-between gap-2"><dt class="text-muted">Last success</dt><dd>{{ formatDateTime(source.last_success_at) }}</dd></div>
          <div v-if="source.retry_after_at" class="flex justify-between gap-2"><dt class="text-muted">Retry after</dt><dd>{{ formatDateTime(source.retry_after_at) }}</dd></div>
          <p v-if="source.retrieval_message" class="break-words text-muted">{{ source.retrieval_message }}</p>
        </dl>
        <div class="mt-auto flex flex-wrap gap-1.5 border-t border-default pt-3">
          <UButton color="neutral" variant="outline" size="xs" @click="selected = source; itemsOpen = true">View records</UButton>
          <template v-if="!source.archived_at">
            <UButton v-if="source.is_active && source.website_ids.length && source.source_type !== 'manual_reference'" size="xs" variant="soft" :disabled="saving" @click="openRefresh(source)">Refresh website sources</UButton>
            <UButton color="neutral" variant="ghost" size="xs" :disabled="saving" @click="openEditor(source)">Edit</UButton>
            <UButton color="neutral" variant="ghost" size="xs" :disabled="saving" @click="updateStatus(source, 'toggle')">{{ source.is_active ? 'Disable' : 'Enable' }}</UButton>
            <UButton color="error" variant="ghost" size="xs" :disabled="saving" @click="archiveTarget = source; archiveOpen = true">Archive</UButton>
          </template>
          <UButton v-else color="neutral" variant="outline" size="xs" :disabled="saving" @click="updateStatus(source, 'restore')">Restore</UButton>
        </div>
      </li>
    </ul>

    <ContentSourceEditor
      v-model:open="editorOpen"
      :source="editing"
      :mediums="mediums"
      :websites="sites.websitesCatalog"
      :saving="saving"
      :error="actionError"
      @save="saveSource"
    />
    <ContentSourceItemsDialog v-model:open="itemsOpen" :source="selected" />
    <UModal v-model:open="refreshOpen" title="Refresh website sources">
      <template #body>
        <form class="space-y-3" @submit.prevent="refreshSources">
          <p class="text-sm text-muted">Queue a refresh of eligible sources assigned to the selected website.</p>
          <label class="space-y-1 text-sm">
            <span>Website</span>
            <select v-model="refreshWebsiteId" required class="w-full rounded-md border border-default bg-default px-3 py-2">
              <option v-for="id in selected?.website_ids ?? []" :key="id" :value="id">{{ siteName(id) }}</option>
            </select>
          </label>
          <UAlert v-if="actionError" color="error" variant="soft" :description="actionError" />
          <UButton type="submit" :loading="saving">Queue refresh</UButton>
        </form>
      </template>
    </UModal>
    <AppConfirmDialog
      v-model:open="archiveOpen"
      title="Archive content source?"
      :description="`Archive ${archiveTarget?.name ?? 'this source'} to stop future retrieval.`"
      confirm-label="Archive"
      confirm-color="error"
      :loading="saving"
      @confirm="archiveTarget && updateStatus(archiveTarget, 'archive')"
    />
  </div>
</template>
