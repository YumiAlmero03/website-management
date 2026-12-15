<script setup lang="ts">
import {
  CheckCircle2,
  ExternalLink,
  FolderKanban,
  Info,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Send,
  Settings,
  XCircle,
} from 'lucide-vue-next'
import type {
  BacklinkIndexingDetailResponse,
  BacklinkIndexingFiltersMeta,
  BacklinkIndexingItem,
  BacklinkIndexingJob,
  BacklinkIndexingListResponse,
  BacklinkIndexingSummary,
  PaginationMeta,
} from '~/types/api'
import {
  GOOGLE_REQUEST_LABELS,
  GOOGLE_STATUS_LABELS,
  INDEXNOW_STATUS_LABELS,
  TWOINDEX_STATUS_LABELS,
  VERIFICATION_STATUS_LABELS,
  backlinkStatusColor,
  buildBacklinkIndexingQuery,
  formatBacklinkPlatform,
  formatBacklinkTier,
} from '~/utils/backlinkIndexing'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

const { request } = useApiClient()
const toast = useToast()

const loading = ref(true)
const triggeringRun = ref<BacklinkIndexingJob['mode'] | null>(null)
const errorMessage = ref('')

const items = ref<BacklinkIndexingItem[]>([])
const meta = ref<PaginationMeta>({ page: 1, page_size: 20, total_items: 0, total_pages: 0 })
const summary = ref<BacklinkIndexingSummary>({
  total_published_backlinks: 0,
  google_indexed: 0,
  google_not_indexed: 0,
  google_not_verifiable: 0,
  pending_verification: 0,
  indexnow_accepted: 0,
  failed_submissions: 0,
  non_indexable_pages: 0,
})
const filtersMeta = ref<BacklinkIndexingFiltersMeta>({
  websites: [],
  mediums: [],
  platforms: [],
  tiers: [],
})
const activeJob = ref<BacklinkIndexingJob | null>(null)
const twoindexAvailable = ref(false)
const confirmTwoindexOpen = ref(false)

// Filters (no manual URL checkboxes)
const selectedWebsiteId = ref<string>('')
const selectedMediumId = ref<string>('')
const selectedPlatform = ref<string>('')
const selectedTier = ref<string>('')
const selectedGoogleStatus = ref<string>('')
const selectedIndexNowStatus = ref<string>('')

// Detail / Inspection & History Modal
const detailModalOpen = ref(false)
const loadingDetail = ref(false)
const detail = ref<BacklinkIndexingDetailResponse | null>(null)
const editModalOpen = ref(false)
const editingBacklink = ref<BacklinkIndexingItem | null>(null)
const requestNote = ref('')
const recordingGoogleRequest = ref(false)
const submittingSitemap = ref(false)
const refreshingTwoindexId = ref<number | null>(null)

let pollTimer: ReturnType<typeof setInterval> | null = null

const statusColor = backlinkStatusColor

const isJobRunning = computed(() =>
  Boolean(activeJob.value && ['queued', 'processing', 'deferred'].includes(activeJob.value.status)),
)
const showTwoindexColumn = computed(() => twoindexAvailable.value || items.value.some(
  item => item.twoindex_status && item.twoindex_status !== 'not_submitted',
))

const progressPercent = computed(() => {
  if (!activeJob.value || !activeJob.value.requested_count) return 0
  return Math.min(
    100,
    Math.round((activeJob.value.processed_count / activeJob.value.requested_count) * 100),
  )
})

function buildQuery(page: number) {
  return buildBacklinkIndexingQuery(page, meta.value.page_size, {
    websiteId: selectedWebsiteId.value,
    mediumId: selectedMediumId.value,
    platform: selectedPlatform.value,
    tier: selectedTier.value,
    googleStatus: selectedGoogleStatus.value,
    indexNowStatus: selectedIndexNowStatus.value,
  })
}

async function loadBacklinks(page = 1, sync = true) {
  loading.value = true
  errorMessage.value = ''
  try {
    const res = await request<BacklinkIndexingListResponse>('/api/v1/backlink-indexing', {
      query: { ...buildQuery(page), sync },
    })
    items.value = res.items
    meta.value = res.meta
    summary.value = res.summary
    filtersMeta.value = res.filters
    activeJob.value = res.active_job
    twoindexAvailable.value = res.twoindex_available
    if (isJobRunning.value) {
      startPolling()
    }
    else {
      stopPolling()
    }
  }
  catch (err) {
    errorMessage.value = extractErrorMessage(err, 'Could not load Backlink Indexing data.')
  }
  finally {
    loading.value = false
  }
}

function startPolling() {
  if (pollTimer) return
  pollTimer = setInterval(() => {
    void pollActiveJob()
  }, 2500)
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function pollActiveJob() {
  if (!activeJob.value) return
  try {
    const updated = await request<BacklinkIndexingJob>(
      `/api/v1/backlink-indexing/jobs/${activeJob.value.id}`,
    )
    activeJob.value = updated
    if (!['queued', 'processing', 'deferred'].includes(updated.status)) {
      stopPolling()
      await loadBacklinks(meta.value.page, false)
    }
  }
  catch {
    stopPolling()
  }
}

async function runIndexing(mode: BacklinkIndexingJob['mode'] = 'standard') {
  if (triggeringRun.value || isJobRunning.value) return
  const submittingToTwoindex = mode === 'twoindex'
  triggeringRun.value = mode
  try {
    const job = await request<BacklinkIndexingJob>('/api/v1/backlink-indexing/run', {
      method: 'POST',
      body: {
        ...(submittingToTwoindex ? { mode } : {}),
        website_id: selectedWebsiteId.value ? Number(selectedWebsiteId.value) : null,
        medium_id: selectedMediumId.value ? Number(selectedMediumId.value) : null,
        platform_key: selectedPlatform.value || null,
        backlink_tier: selectedTier.value || null,
        google_index_status: selectedGoogleStatus.value || null,
        indexnow_status: selectedIndexNowStatus.value || null,
      },
    })
    if (submittingToTwoindex) confirmTwoindexOpen.value = false
    activeJob.value = job
    if (job.requested_count === 0) {
      toast.add({
        title: submittingToTwoindex ? 'No eligible backlinks for 2index' : 'No pending backlinks to check',
        description: submittingToTwoindex
          ? undefined
          : 'All matching published backlinks are already indexed, recently checked, or in an active job.',
        color: 'info',
      })
    }
    else {
      toast.add({
        title: submittingToTwoindex
          ? `Queued ${job.requested_count} backlink(s) for 2index`
          : `Queued ${job.requested_count} backlink(s)`,
        description: 'Processing runs in the background; you may safely leave this page.',
        color: 'success',
      })
      startPolling()
    }
    await loadBacklinks(meta.value.page, false)
  }
  catch (err) {
    toast.add({
      title: submittingToTwoindex ? 'Could not queue 2index submission' : 'Run Indexing failed',
      description: extractErrorMessage(err, 'Could not start backlink indexing.'),
      color: 'error',
    })
  }
  finally {
    triggeringRun.value = null
  }
}

async function refreshTwoindexStatus() {
  const id = detail.value?.item.id
  if (!id || refreshingTwoindexId.value !== null) return
  refreshingTwoindexId.value = id
  try {
    const updated = await request<BacklinkIndexingDetailResponse>(
      `/api/v1/backlink-indexing/${id}/twoindex/status`, { method: 'POST' },
    )
    if (detail.value?.item.id === id) detail.value = updated
    items.value = items.value.map(item => item.id === id ? updated.item : item)
  }
  catch (err) {
    toast.add({
      title: 'Could not refresh 2index status',
      description: extractErrorMessage(err, 'Check the project and try again.'),
      color: 'error',
    })
  }
  finally {
    refreshingTwoindexId.value = null
  }
}

async function cancelJob() {
  if (!activeJob.value) return
  try {
    activeJob.value = await request<BacklinkIndexingJob>(
      `/api/v1/backlink-indexing/jobs/${activeJob.value.id}/cancel`,
      { method: 'POST' },
    )
    stopPolling()
    await loadBacklinks(meta.value.page, false)
  }
  catch (err) {
    toast.add({
      title: 'Cancel failed',
      description: extractErrorMessage(err, 'Could not cancel indexing job.'),
      color: 'error',
    })
  }
}

async function retryJob() {
  if (!activeJob.value) return
  try {
    activeJob.value = await request<BacklinkIndexingJob>(
      `/api/v1/backlink-indexing/jobs/${activeJob.value.id}/retry`,
      { method: 'POST' },
    )
    startPolling()
  }
  catch (err) {
    toast.add({
      title: 'Retry failed',
      description: extractErrorMessage(err, 'Could not retry indexing job.'),
      color: 'error',
    })
  }
}

function openEditUrlModal(item: BacklinkIndexingItem) {
  editingBacklink.value = item
  editModalOpen.value = true
}

function handleBacklinkUpdated() {
  void loadBacklinks(meta.value.page, false)
}

async function openDetail(item: BacklinkIndexingItem) {
  detailModalOpen.value = true
  loadingDetail.value = true
  requestNote.value = ''
  try {
    detail.value = await request<BacklinkIndexingDetailResponse>(
      `/api/v1/backlink-indexing/${item.id}`,
    )
  }
  catch (err) {
    toast.add({
      title: 'Could not load backlink detail',
      description: extractErrorMessage(err, 'Failed to fetch inspection details.'),
      color: 'error',
    })
  }
  finally {
    loadingDetail.value = false
  }
}

async function recordGoogleRequest() {
  if (!detail.value) return
  recordingGoogleRequest.value = true
  try {
    const updatedItem = await request<BacklinkIndexingItem>(
      `/api/v1/backlink-indexing/${detail.value.item.id}/record-google-request`,
      {
        method: 'POST',
        body: { note: requestNote.value.trim() || null },
      },
    )
    detail.value.item = updatedItem
    toast.add({ title: 'Google Search Console request recorded', color: 'success' })
    await openDetail(updatedItem)
    await loadBacklinks(meta.value.page, false)
  }
  catch (err) {
    toast.add({
      title: 'Could not record Google request',
      description: extractErrorMessage(err, 'Verify Search Console authorization for this host.'),
      color: 'error',
    })
  }
  finally {
    recordingGoogleRequest.value = false
  }
}

async function submitWebsiteSitemap(websiteId: number) {
  submittingSitemap.value = true
  try {
    const res = await request<{ message: string }>('/api/v1/backlink-indexing/submit-sitemap', {
      method: 'POST',
      body: { website_id: websiteId },
    })
    toast.add({ title: 'Sitemap submitted', description: res.message, color: 'success' })
  }
  catch (err) {
    toast.add({
      title: 'Sitemap submission failed',
      description: extractErrorMessage(err, 'No verified Search Console property or sitemap configured.'),
      color: 'error',
    })
  }
  finally {
    submittingSitemap.value = false
  }
}

function clearFilters() {
  selectedWebsiteId.value = ''
  selectedMediumId.value = ''
  selectedPlatform.value = ''
  selectedTier.value = ''
  selectedGoogleStatus.value = ''
  selectedIndexNowStatus.value = ''
}

watch(
  [
    selectedWebsiteId,
    selectedMediumId,
    selectedPlatform,
    selectedTier,
    selectedGoogleStatus,
    selectedIndexNowStatus,
  ],
  () => {
    void loadBacklinks(1, false)
  },
)

onMounted(() => {
  void loadBacklinks(1, true)
})

onUnmounted(() => {
  stopPolling()
})
</script>

<template>
  <div class="space-y-5">
    <!-- Header -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold text-slate-900 dark:text-slate-100">
          Backlink Indexing
        </h1>
        <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
          Search engine discovery, technical verification, IndexNow notifications, and Search Console inspection across published backlinks.
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <NuxtLink to="/settings#indexing-integrations">
          <UButton size="sm" color="neutral" variant="outline">
            <Settings class="mr-1.5 h-3.5 w-3.5" />
            Indexing Integrations
          </UButton>
        </NuxtLink>
        <UButton
          v-if="twoindexAvailable"
          color="neutral"
          variant="outline"
          size="sm"
          :loading="triggeringRun === 'twoindex' || (isJobRunning && activeJob?.mode === 'twoindex')"
          :disabled="triggeringRun !== null || isJobRunning"
          @click="confirmTwoindexOpen = true"
        >
          <Send class="mr-1.5 h-3.5 w-3.5" />
          Submit via 2index
        </UButton>
        <UButton
          color="primary"
          size="sm"
          :loading="triggeringRun === 'standard' || (isJobRunning && activeJob?.mode !== 'twoindex')"
          :disabled="triggeringRun !== null || isJobRunning"
          @click="runIndexing()"
        >
          <Play class="mr-1.5 h-3.5 w-3.5" />
          {{ isJobRunning && activeJob?.mode !== 'twoindex' ? `Processing (${activeJob?.progress_count}/${activeJob?.requested_count})` : 'Run Indexing' }}
        </UButton>
      </div>
    </div>

    <!-- Background Progress Banner -->
    <div
      v-if="activeJob && (isJobRunning || activeJob.status === 'failed' || activeJob.status === 'completed')"
      class="rounded-lg border border-slate-200 bg-white px-4 py-3 text-xs dark:border-slate-800 dark:bg-slate-900"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <UBadge :color="statusColor(activeJob.status)" variant="subtle" size="xs">
            {{ activeJob.status }}
          </UBadge>
          <span class="font-medium">
            {{ activeJob.mode === 'twoindex' ? '2index job' : 'Job' }} #{{ activeJob.id }}: {{ activeJob.processed_count }} / {{ activeJob.requested_count }} processed
          </span>
          <span class="text-slate-500">
            <template v-if="activeJob.mode === 'twoindex'">· 2index accepted {{ activeJob.twoindex_accepted_count }}</template>
            <template v-else>· Verified {{ activeJob.verified_count }} · Google indexed {{ activeJob.google_indexed_count }} · IndexNow accepted {{ activeJob.indexnow_accepted_count }}</template>
            · Skipped {{ activeJob.skipped_count }} · Failed {{ activeJob.failed_count }}
          </span>
        </div>
        <div class="flex items-center gap-2">
          <UButton
            v-if="isJobRunning && (activeJob.mode !== 'twoindex' || activeJob.status !== 'processing')"
            size="xs"
            color="error"
            variant="outline"
            @click="cancelJob"
          >
            <XCircle class="mr-1 h-3 w-3" />
            Cancel
          </UButton>
          <UButton
            v-if="activeJob.status === 'deferred' || (activeJob.mode !== 'twoindex' && ['failed', 'cancelled'].includes(activeJob.status))"
            size="xs"
            color="primary"
            variant="soft"
            @click="retryJob"
          >
            <RotateCcw class="mr-1 h-3 w-3" />
            Retry
          </UButton>
        </div>
      </div>
      <div v-if="isJobRunning" class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
        <div
          class="h-full bg-teal-600 transition-all"
          :style="{ width: `${progressPercent}%` }"
        />
      </div>
      <p v-if="activeJob.deferred_reason" class="mt-1 text-amber-600 dark:text-amber-400">
        {{ activeJob.deferred_reason }}
      </p>
      <p v-if="activeJob.error_message" class="mt-1 text-rose-600 dark:text-rose-400">
        {{ activeJob.error_message }}
      </p>
    </div>

    <!-- 8 Summary Counts (Submission acceptance never counted as confirmed indexing) -->
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-4 xl:grid-cols-8">
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">Total Published Backlinks</p>
        <p class="mt-1 text-lg font-semibold">{{ summary.total_published_backlinks }}</p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">Google Indexed</p>
        <p class="mt-1 text-lg font-semibold text-emerald-600">{{ summary.google_indexed }}</p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">Google Not Indexed</p>
        <p class="mt-1 text-lg font-semibold text-amber-600">{{ summary.google_not_indexed }}</p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">Google Not Verifiable</p>
        <p class="mt-1 text-lg font-semibold text-slate-500">{{ summary.google_not_verifiable }}</p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">Pending Verification</p>
        <p class="mt-1 text-lg font-semibold text-sky-600">{{ summary.pending_verification }}</p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">IndexNow Accepted</p>
        <p class="mt-1 text-lg font-semibold text-teal-600">{{ summary.indexnow_accepted }}</p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">Failed Submissions</p>
        <p class="mt-1 text-lg font-semibold text-rose-600">{{ summary.failed_submissions }}</p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] text-slate-500">Non-Indexable Pages</p>
        <p class="mt-1 text-lg font-semibold text-rose-600">{{ summary.non_indexable_pages }}</p>
      </div>
    </div>

    <!-- Filters Bar -->
    <div class="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-white p-3 text-xs dark:border-slate-800 dark:bg-slate-900">
      <select
        v-model="selectedWebsiteId"
        aria-label="Website filter"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
      >
        <option value="">All Websites</option>
        <option v-for="w in filtersMeta.websites" :key="w.id" :value="String(w.id)">
          {{ w.name }}
        </option>
      </select>

      <select
        v-model="selectedMediumId"
        aria-label="Medium filter"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
      >
        <option value="">All Mediums</option>
        <option v-for="m in filtersMeta.mediums" :key="m.id" :value="String(m.id)">
          {{ m.account_name }}
        </option>
      </select>

      <select
        v-model="selectedPlatform"
        aria-label="Platform filter"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
      >
        <option value="">All Platforms</option>
        <option v-for="p in filtersMeta.platforms" :key="p.value" :value="p.value">
          {{ p.label }}
        </option>
      </select>

      <select
        v-model="selectedTier"
        aria-label="Backlink tier filter"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
      >
        <option value="">All Tiers</option>
        <option value="unclassified">Unclassified</option>
        <option value="tier_1">Tier 1</option>
        <option value="tier_2">Tier 2</option>
        <option value="tier_3">Tier 3</option>
      </select>

      <select
        v-model="selectedGoogleStatus"
        aria-label="Google indexing status filter"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
      >
        <option value="">All Google Statuses</option>
        <option v-for="(label, val) in GOOGLE_STATUS_LABELS" :key="val" :value="val">
          {{ label }}
        </option>
      </select>

      <select
        v-model="selectedIndexNowStatus"
        aria-label="IndexNow status filter"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
      >
        <option value="">All IndexNow Statuses</option>
        <option v-for="(label, val) in INDEXNOW_STATUS_LABELS" :key="val" :value="val">
          {{ label }}
        </option>
      </select>

      <div class="ml-auto flex items-center gap-2">
        <UButton size="xs" color="neutral" variant="ghost" @click="clearFilters">
          Clear Filters
        </UButton>
        <UButton size="xs" color="neutral" variant="outline" :loading="loading" @click="loadBacklinks(meta.page, true)">
          <RefreshCw class="mr-1 h-3.5 w-3.5" />
          Sync &amp; Refresh
        </UButton>
      </div>
    </div>

    <p class="flex items-center gap-1.5 text-[11px] text-slate-500">
      <Info class="h-3.5 w-3.5 shrink-0" />
      <span>Eligible URLs are selected automatically from Backlink Bank and publication records. IndexNow acceptance never marks a URL as Google-indexed.</span>
    </p>

    <!-- Backlink Table -->
    <section class="rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
      <div v-if="loading && !items.length" class="p-4">
        <USkeleton class="h-56 w-full" />
      </div>

      <AppErrorState
        v-else-if="errorMessage"
        class="m-4"
        title="Could not load backlinks"
        :message="errorMessage"
        retryable
        @retry="loadBacklinks(meta.page, true)"
      />

      <AppEmptyState
        v-else-if="!items.length"
        title="No published backlinks matched"
        description="Publish backlinks through Editorial Planner, Social Media, or Mediums, or clear active filters."
        icon="Link2"
      />

      <div v-else class="overflow-x-auto">
        <table class="min-w-full divide-y divide-slate-200 text-left text-xs dark:divide-slate-800">
          <thead class="bg-slate-50 text-slate-500 dark:bg-slate-950/60 dark:text-slate-400">
            <tr>
              <th class="px-3 py-2.5 font-medium">Published Backlink URL</th>
              <th class="px-3 py-2.5 font-medium">Platform</th>
              <th class="px-3 py-2.5 font-medium">Medium Account</th>
              <th class="px-3 py-2.5 font-medium">Root Target Website</th>
              <th class="px-3 py-2.5 font-medium">Tier</th>
              <th class="px-3 py-2.5 font-medium">Published</th>
              <th class="px-3 py-2.5 font-medium">Backlink Verification</th>
              <th class="px-3 py-2.5 font-medium">HTTP</th>
              <th class="px-3 py-2.5 font-medium">Google Indexing</th>
              <th class="px-3 py-2.5 font-medium">IndexNow</th>
              <th v-if="showTwoindexColumn" class="px-3 py-2.5 font-medium">2index</th>
              <th class="px-3 py-2.5 font-medium">Last Checked</th>
              <th class="px-3 py-2.5 font-medium">Last Submitted</th>
              <th class="px-3 py-2.5 font-medium">Next Check</th>
              <th class="px-3 py-2.5 text-right font-medium">Actions</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100 dark:divide-slate-800/80">
            <tr v-for="item in items" :key="item.id" class="hover:bg-slate-50/70 dark:hover:bg-slate-800/40">
              <td class="max-w-xs px-3 py-2.5 align-top">
                <a
                  :href="item.referring_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex items-center gap-1 break-all font-medium text-teal-700 hover:underline dark:text-teal-300"
                >
                  <span>{{ item.referring_url }}</span>
                  <ExternalLink class="h-3 w-3 shrink-0" />
                </a>
                <p v-if="item.destination_url" class="mt-0.5 truncate text-[10px] text-slate-500" :title="item.destination_url">
                  &rarr; {{ item.destination_url }}
                </p>
              </td>
              <td class="px-3 py-2.5 align-top whitespace-nowrap">
                {{ formatBacklinkPlatform(item.platform_key) }}
              </td>
              <td class="px-3 py-2.5 align-top">
                {{ item.medium_account_name || '—' }}
              </td>
              <td class="px-3 py-2.5 align-top">
                <NuxtLink
                  :to="`/websites/${item.root_website_id}?tab=backlink_bank&backlink_id=${item.id}`"
                  class="font-medium text-slate-800 hover:text-teal-700 hover:underline dark:text-slate-200"
                >
                  {{ item.root_website_name }}
                </NuxtLink>
              </td>
              <td class="px-3 py-2.5 align-top whitespace-nowrap">
                <UBadge color="neutral" variant="soft" size="xs">
                  {{ formatBacklinkTier(item.backlink_tier) }}
                </UBadge>
                <UBadge
                  v-if="item.duplicate_review_required"
                  color="warning"
                  variant="subtle"
                  size="xs"
                  class="mt-1 block w-fit"
                >
                  Duplicate review
                </UBadge>
              </td>
              <td class="px-3 py-2.5 align-top whitespace-nowrap text-[11px] text-slate-500">
                {{ formatDateTime(item.published_at) }}
              </td>
              <td class="px-3 py-2.5 align-top">
                <UBadge :color="statusColor(item.backlink_verification_status)" variant="subtle" size="xs">
                  {{ VERIFICATION_STATUS_LABELS[item.backlink_verification_status] || item.backlink_verification_status }}
                </UBadge>
              </td>
              <td class="px-3 py-2.5 align-top whitespace-nowrap">
                <span v-if="item.http_status" class="font-mono text-[11px]">{{ item.http_status }}</span>
                <span v-else class="text-slate-400">—</span>
                <p v-if="item.is_indexable === false" class="text-[10px] text-rose-500">Non-indexable</p>
              </td>
              <td class="px-3 py-2.5 align-top">
                <UBadge :color="statusColor(item.google_index_status)" variant="subtle" size="xs">
                  {{ GOOGLE_STATUS_LABELS[item.google_index_status] || item.google_index_status }}
                </UBadge>
                <p class="mt-0.5 text-[10px] text-slate-500">
                  Req: {{ GOOGLE_REQUEST_LABELS[item.google_request_status] || item.google_request_status }}
                </p>
              </td>
              <td class="px-3 py-2.5 align-top">
                <UBadge :color="statusColor(item.indexnow_status)" variant="subtle" size="xs">
                  {{ INDEXNOW_STATUS_LABELS[item.indexnow_status] || item.indexnow_status }}
                </UBadge>
              </td>
              <td v-if="showTwoindexColumn" class="px-3 py-2.5 align-top">
                <UBadge :color="statusColor(item.twoindex_status)" variant="subtle" size="xs">
                  {{ TWOINDEX_STATUS_LABELS[item.twoindex_status] || item.twoindex_status }}
                </UBadge>
              </td>
              <td class="px-3 py-2.5 align-top whitespace-nowrap text-[11px] text-slate-500">
                {{ formatDateTime(item.last_checked_at) }}
              </td>
              <td class="px-3 py-2.5 align-top whitespace-nowrap text-[11px] text-slate-500">
                {{ formatDateTime(item.last_submitted_at) }}
              </td>
              <td class="px-3 py-2.5 align-top whitespace-nowrap text-[11px] text-slate-500">
                {{ formatDateTime(item.next_scheduled_check_at) }}
              </td>
              <td class="px-3 py-2.5 align-top text-right whitespace-nowrap">
                <div class="inline-flex items-center gap-1">
                  <NuxtLink
                    :to="`/websites/${item.root_website_id}?tab=backlink_bank&backlink_id=${item.id}`"
                    title="Open Backlink Bank record"
                  >
                    <UButton size="xs" color="neutral" variant="ghost">
                      <FolderKanban class="h-3.5 w-3.5" />
                    </UButton>
                  </NuxtLink>
                  <UButton
                    v-if="item.can_edit_url"
                    size="xs"
                    color="neutral"
                    variant="outline"
                    @click="openEditUrlModal(item)"
                  >
                    <Pencil class="mr-1 h-3 w-3" />
                    Edit URL
                  </UButton>
                  <UButton size="xs" color="neutral" variant="outline" @click="openDetail(item)">
                    Details
                  </UButton>
                </div>
              </td>
            </tr>
          </tbody>
        </table>

        <div v-if="meta.total_pages > 1" class="flex items-center justify-between border-t border-slate-200 px-4 py-3 dark:border-slate-800">
          <span class="text-xs text-slate-500">
            Page {{ meta.page }} of {{ meta.total_pages }} ({{ meta.total_items }} backlinks)
          </span>
          <UPagination
            :page="meta.page"
            :total="meta.total_items"
            :items-per-page="meta.page_size"
            size="sm"
            @update:page="(p: number) => loadBacklinks(p, false)"
          />
        </div>
      </div>
    </section>

    <AddBacklinkModal
      v-model:open="editModalOpen"
      :editing-backlink="editingBacklink"
      @saved="handleBacklinkUpdated"
    />

    <UModal v-model:open="confirmTwoindexOpen" title="Submit backlinks via 2index">
      <template #body>
        <p class="text-sm text-muted">
          This sends verified, indexable backlinks matching the current filters to the configured 2index project for Google. Submissions can use account credits. Google indexing status is tracked separately.
        </p>
      </template>
      <template #footer>
        <UButton color="neutral" variant="outline" :disabled="triggeringRun !== null" @click="confirmTwoindexOpen = false">
          Cancel
        </UButton>
        <UButton :loading="triggeringRun === 'twoindex'" @click="runIndexing('twoindex')">
          Submit via 2index
        </UButton>
      </template>
    </UModal>

    <!-- Backlink Inspection & Submission History Modal -->
    <UModal v-model:open="detailModalOpen" title="Backlink Inspection & Indexing Details">
      <template #body>
        <div v-if="loadingDetail" class="py-6">
          <USkeleton class="h-40 w-full" />
        </div>
        <div v-else-if="detail" class="space-y-4 text-xs">
          <div class="rounded-md bg-slate-50 p-3 dark:bg-slate-950/60">
            <p class="break-all font-semibold text-slate-900 dark:text-slate-100">
              {{ detail.item.referring_url }}
            </p>
            <p class="mt-1 text-slate-500">
              Destination: {{ detail.item.destination_url || '—' }} · Found Anchor: {{ detail.item.found_anchor_text || detail.item.anchor_text || '—' }} · Rel: {{ detail.item.found_link_rel || 'follow' }}
            </p>
          </div>

          <div class="grid grid-cols-2 gap-3 rounded-md border border-slate-200 p-3 dark:border-slate-800">
            <div>
              <p class="font-semibold text-slate-800 dark:text-slate-200">Technical Inspection</p>
              <p class="mt-1">HTTP: {{ detail.item.http_status ?? '—' }} ({{ detail.item.http_accessible ? 'Accessible' : 'Unavailable' }})</p>
              <p>Fetch method: {{ detail.item.fetch_method || '—' }}</p>
              <p>Robots.txt allowed: {{ detail.item.robots_txt_allowed === null ? '—' : detail.item.robots_txt_allowed }}</p>
              <p>Meta robots: {{ detail.item.meta_robots || '—' }}</p>
              <p>X-Robots-Tag: {{ detail.item.x_robots_tag || '—' }}</p>
              <p class="break-all">HTML canonical: {{ detail.item.html_canonical_url || '—' }}</p>
              <p v-if="detail.item.non_indexable_reason" class="text-rose-600">{{ detail.item.non_indexable_reason }}</p>
            </div>

            <div>
              <p class="font-semibold text-slate-800 dark:text-slate-200">Google URL Inspection</p>
              <p class="mt-1">Property: {{ detail.item.google_property_url || 'Not Verifiable' }}</p>
              <p>Verdict: {{ detail.item.gsc_verdict || '—' }}</p>
              <p>Coverage: {{ detail.item.gsc_coverage_state || '—' }}</p>
              <p>Indexing state: {{ detail.item.gsc_indexing_state || '—' }}</p>
              <p>Page fetch / Robots: {{ detail.item.gsc_page_fetch_state || '—' }} / {{ detail.item.gsc_robots_txt_state || '—' }}</p>
              <p class="break-all">Google canonical: {{ detail.item.gsc_google_canonical || '—' }}</p>
              <p class="break-all">User canonical: {{ detail.item.gsc_user_canonical || '—' }}</p>
              <p>Last crawl: {{ formatDateTime(detail.item.gsc_last_crawl_time) }}</p>
            </div>
          </div>

          <!-- Search Console Request Indexing Workflow (Official URL Inspection link + Record Submitted) -->
          <div class="space-y-2 rounded-md border border-slate-200 p-3 dark:border-slate-800">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div>
                <p class="font-semibold">Google Search Console Request Indexing</p>
                <p class="text-[11px] text-slate-500">
                  Google URL Inspection checks status only. For authorized pages, open Search Console Request Indexing and record submission to schedule follow-up checks.
                </p>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                <a
                  v-if="detail.item.gsc_search_console_url || detail.item.gsc_inspection_result_url"
                  :href="detail.item.gsc_inspection_result_url || detail.item.gsc_search_console_url || '#'"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <UButton size="xs" color="neutral" variant="outline">
                    <ExternalLink class="mr-1 h-3 w-3" />
                    Open in Search Console
                  </UButton>
                </a>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="outline"
                  :loading="submittingSitemap"
                  @click="submitWebsiteSitemap(detail.item.root_website_id)"
                >
                  Submit Sitemap
                </UButton>
              </div>
            </div>
            <div class="flex flex-wrap items-center gap-2">
              <UInput v-model="requestNote" placeholder="Optional note (e.g. Requested via GSC UI)" class="flex-1" />
              <UButton
                size="xs"
                color="primary"
                :disabled="!detail.item.google_property_url || detail.item.is_indexable === false"
                :loading="recordingGoogleRequest"
                @click="recordGoogleRequest"
              >
                <CheckCircle2 class="mr-1 h-3.5 w-3.5" />
                Record Google Request
              </UButton>
            </div>
          </div>

          <div
            v-if="twoindexAvailable || detail.item.twoindex_project_id"
            class="space-y-2 rounded-md border border-slate-200 p-3 dark:border-slate-800"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <span class="font-semibold">2index submission</span>
                <UBadge :color="statusColor(detail.item.twoindex_status)" variant="subtle" size="xs">
                  {{ TWOINDEX_STATUS_LABELS[detail.item.twoindex_status] || detail.item.twoindex_status }}
                </UBadge>
              </div>
              <UButton
                v-if="twoindexAvailable"
                size="xs"
                color="neutral"
                variant="outline"
                :loading="refreshingTwoindexId === detail.item.id"
                @click="refreshTwoindexStatus"
              >
                <RefreshCw class="mr-1 h-3 w-3" />
                Check 2index status
              </UButton>
            </div>
            <p v-if="detail.item.twoindex_project_id">Project {{ detail.item.twoindex_project_id }}</p>
            <p v-if="detail.item.twoindex_provider_status">Provider status {{ detail.item.twoindex_provider_status }}</p>
            <p v-if="detail.item.twoindex_submitted_at">Submitted {{ formatDateTime(detail.item.twoindex_submitted_at) }}</p>
            <p v-if="detail.item.twoindex_last_response" class="text-muted">{{ detail.item.twoindex_last_response }}</p>
          </div>

          <!-- History Timeline -->
          <div>
            <p class="mb-2 font-semibold">Submission &amp; Inspection History</p>
            <p v-if="!detail.history.length" class="text-slate-500">No recorded history yet.</p>
            <div v-else class="max-h-52 space-y-1.5 overflow-y-auto">
              <div
                v-for="h in detail.history"
                :key="h.id"
                class="flex items-start justify-between gap-2 rounded border border-slate-100 px-2.5 py-1.5 dark:border-slate-800"
              >
                <div>
                  <span class="font-medium">{{ h.provider }} · {{ h.action }}</span>
                  <UBadge :color="statusColor(h.outcome)" variant="subtle" size="xs" class="ml-1.5">
                    {{ h.outcome }}
                  </UBadge>
                  <p v-if="h.error_message" class="mt-0.5 text-[11px] text-rose-500">{{ h.error_message }}</p>
                </div>
                <span class="whitespace-nowrap text-[10px] text-slate-500">
                  <template v-if="h.http_status">HTTP {{ h.http_status }} · </template>{{ formatDateTime(h.created_at) }}
                </span>
              </div>
            </div>
          </div>
        </div>
      </template>
    </UModal>
  </div>
</template>
