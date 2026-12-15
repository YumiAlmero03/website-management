<script setup lang="ts">
import { ExternalLink, Plus, RefreshCw } from 'lucide-vue-next'
import type { AutomationJob } from '~/types/automation'
import type { ContentSource, ContentSourceInput, ContentSourceType } from '~/types/contentSources'
import type { Medium } from '~/types/mediums'
import { refreshInProgress, sourceRefreshError, sourceTypes, sourceUsageModes } from '~/utils/contentSources'
import { extractErrorMessage } from '~/utils/format'
import { publicHttpLink } from '~/utils/mediums'

const api = useContentSourcesApi()
const automation = useAutomationApi()
const ui = useUiStore()
const mediumApi = useMediumsApi()
const toast = useToast()
const sources = ref<ContentSource[]>([])
const mediums = ref<Medium[]>([])
const search = ref('')
const type = ref<ContentSourceType | ''>('')
const status = ref<'all' | 'active' | 'disabled' | 'archived'>('all')
const loading = ref(false)
const error = ref('')
const mediumLoading = ref(true)
const mediumError = ref('')
const editorOpen = ref(false)
const itemsOpen = ref(false)
const archiveOpen = ref(false)
const editing = ref<ContentSource | null>(null)
const selectedId = ref<number | null>(null)
const selected = computed(() => sources.value.find(source => source.id === selectedId.value) ?? null)
const archiveTarget = ref<ContentSource | null>(null)
const saving = ref(false)
const refreshingId = ref<number | null>(null)
const refreshJobs = ref<Partial<Record<number, AutomationJob>>>({})
const timers = new Map<number, ReturnType<typeof setTimeout>>()
let disposed = false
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

async function load() {
  const current = ++version
  loading.value = true
  error.value = ''
  try {
    const response = await api.list({ include_archived: status.value === 'archived' })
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
  mediumLoading.value = true
  mediumError.value = ''
  try {
    mediums.value = (await mediumApi.list({ include_archived: false })).items
  } catch (err) {
    mediumError.value = extractErrorMessage(err, 'Could not load medium accounts.')
  } finally {
    mediumLoading.value = false
  }
}

function mediumName(id: number) {
  const medium = mediums.value.find(item => item.id === id)
  return medium ? `${medium.account_name} · ${medium.platform_name}` : `Medium #${id}`
}

function websiteName(id: number) {
  return ui.websitesCatalog.find(site => site.id === id)?.name ?? `Website #${id}`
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

async function trackRefresh(sourceId: number, job: AutomationJob) {
  if (disposed) return
  refreshJobs.value[sourceId] = job
  if (refreshInProgress(job)) {
    const timer = setTimeout(async () => {
      timers.delete(sourceId)
      try {
        await trackRefresh(sourceId, await automation.getJob(job.id))
      }
      catch (err) {
        delete refreshJobs.value[sourceId]
        toast.add({
          title: `Could not check refresh job #${job.id}`,
          description: extractErrorMessage(err, 'Check the job history in Automation.'),
          color: 'error',
        })
      }
    }, job.status === 'deferred' ? 15000 : 3000)
    timers.set(sourceId, timer)
    return
  }
  try {
    const latest = await api.get(sourceId)
    if (disposed) return
    sources.value = sources.value.map(source => source.id === sourceId ? latest : source)
    const failure = sourceRefreshError(job, latest)
    toast.add({
      title: failure ? `${latest.name} refresh failed` : `${latest.name} refreshed`,
      description: failure ?? latest.retrieval_message ?? undefined,
      color: failure ? 'error' : latest.retrieval_status === 'partial' ? 'warning' : 'success',
    })
  }
  finally {
    delete refreshJobs.value[sourceId]
  }
}

async function refreshSource(source: ContentSource) {
  if (refreshingId.value !== null || refreshJobs.value[source.id]) return
  refreshingId.value = source.id
  try {
    const website = ui.websitesCatalog.find(site => site.status === 'active' && source.website_ids.includes(site.id))
    const job = await api.refresh(source.id, website?.id)
    await trackRefresh(source.id, job)
  }
  catch (err) {
    toast.add({
      title: 'Could not refresh source',
      description: extractErrorMessage(err, 'Could not request a refresh.'),
      color: 'error',
    })
  }
  finally {
    refreshingId.value = null
  }
}

watch(status, () => void load())
onMounted(() => {
  if (!ui.filtersLoaded) void ui.refreshGlobalSelectors()
  void load()
  void loadMediums()
})
onBeforeUnmount(() => {
  disposed = true
  for (const timer of timers.values()) clearTimeout(timer)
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
          <p class="mt-1 text-xs text-muted">{{ sourceTypes[source.source_type] }} · Refresh interval {{ source.refresh_interval_minutes }} min</p>
          <a v-if="publicHttpLink(source.source_url)" :href="publicHttpLink(source.source_url)" target="_blank" rel="noopener noreferrer" class="mt-1 inline-flex items-center gap-1 text-xs text-primary">
            Open source <ExternalLink class="h-3 w-3" />
          </a>
        </div>
        <div class="flex flex-wrap gap-1">
          <UBadge v-if="!source.website_ids.length" color="neutral" variant="soft" size="sm">All active websites</UBadge>
          <UBadge v-for="websiteId in source.website_ids" :key="websiteId" color="neutral" variant="soft" size="sm">{{ websiteName(websiteId) }}</UBadge>
        </div>
        <div class="flex flex-wrap gap-1">
          <UBadge v-for="mode in source.usage_modes" :key="mode" color="neutral" variant="outline" size="sm">{{ sourceUsageModes[mode] }}</UBadge>
        </div>
        <div class="flex flex-wrap gap-1">
          <UBadge v-if="!source.medium_ids.length" color="neutral" variant="soft" size="sm">All active mediums</UBadge>
          <UBadge v-for="mediumId in source.medium_ids" :key="mediumId" color="primary" variant="outline" size="sm">{{ mediumName(mediumId) }}</UBadge>
        </div>
        <ContentSourceRefreshSummary :source="source" :job="refreshJobs[source.id]" />
        <div class="mt-auto flex flex-wrap gap-1.5 border-t border-default pt-3">
          <UButton color="neutral" variant="outline" size="xs" @click="selectedId = source.id; itemsOpen = true">View records</UButton>
          <template v-if="!source.archived_at">
            <UButton
              v-if="source.is_active && source.source_url && source.source_type !== 'manual_reference'"
              size="xs"
              variant="soft"
              :loading="refreshingId === source.id || !!refreshJobs[source.id]"
              :disabled="saving || refreshingId !== null || !!refreshJobs[source.id]"
              @click="refreshSource(source)"
            >Refresh source</UButton>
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
      :websites="ui.websitesCatalog"
      :mediums="mediums"
      :medium-loading="mediumLoading"
      :medium-error="mediumError"
      :saving="saving"
      :error="actionError"
      @save="saveSource"
    />
    <ContentSourceItemsDialog v-model:open="itemsOpen" :source="selected" :job="selected ? refreshJobs[selected.id] : undefined" />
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
