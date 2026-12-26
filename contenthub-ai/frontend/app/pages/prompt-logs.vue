<script setup lang="ts">
import { ChevronLeft, ChevronRight, Loader2, RefreshCw } from 'lucide-vue-next'
import type { AiGenerationLogItem, AiGenerationLogListResponse, AiPromptLogDetail, AiProviderItem } from '~/types/api'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

const { request } = useApiClient()
const timezone = String(useRuntimeConfig().public.defaultTimezone || 'Asia/Manila')
const uiStore = useUiStore()
const pageSize = 20
const page = ref(1)
const providers = ref<AiProviderItem[]>([])
const logs = ref<AiGenerationLogListResponse | null>(null)
const loading = ref(true)
const listError = ref<string | null>(null)
const modelSearch = ref('')
const providerFilter = ref('all')
const taskFilter = ref('all')
const statusFilter = ref('all')
let listRequest = 0

const detailOpen = ref(false)
const selected = ref<AiGenerationLogItem | null>(null)
const detail = ref<AiPromptLogDetail | null>(null)
const detailLoading = ref(false)
const detailRefreshing = ref(false)
const detailError = ref<string | null>(null)
const nowTick = ref(Date.now())
let detailRequest = 0
let listPollTimer: ReturnType<typeof setInterval> | null = null
let detailPollTimer: ReturnType<typeof setInterval> | null = null
let clockTimer: ReturnType<typeof setInterval> | null = null

const providerItems = computed(() => [
  { label: 'All providers', value: 'all' },
  ...providers.value.map(provider => ({ label: provider.name, value: String(provider.id) })),
])
const taskLabels: Record<string, string> = {
  social_generation: 'Social drafts',
  weekly_relevance: 'Weekly backlink relevance',
  weekly_social_batch: 'Weekly social captions',
  social_image_generation: 'Social image generation',
  blog_image_generation: 'Blog Planner image generation',
  editorial_image_generation: 'Editorial blog image generation',
  article_generation: 'Article / Blog generation',
  knowledge_analysis: 'Website knowledge',
  keyword_refinement: 'Keyword refinement',
  blog_category_classification: 'Blog category discovery',
  blog_keyword_research: 'Blog keyword research',
  blog_topic_similarity: 'Blog duplicate check',
  planned_keyword_generation: 'Planned keyword generation',
  planned_keyword_preparation: 'Planned keyword preparation',
  blog_research: 'Blog research evidence',
  blog_link_relevance: 'Blog internal link check',
  content_source_extraction: 'Content source AI',
  editorial_topic_suggestion: 'Editorial topic ideas',
  editorial_backlink_copy: 'Editorial backlink copy',
  editorial_random_ideas: 'Editorial random ideas',
  web_fetch_analysis: 'Web Fetch analysis',
  connection_probe: 'Connection test',
}
const taskItems = [
  { label: 'All tasks', value: 'all' },
  ...Object.entries(taskLabels).map(([value, label]) => ({ label, value })),
]
const statusItems = [
  { label: 'All statuses', value: 'all' },
  { label: 'Processing', value: 'processing' },
  { label: 'Succeeded', value: 'succeeded' },
  { label: 'Failed', value: 'failed' },
  { label: 'Invalid response', value: 'invalid_response' },
  { label: 'Timed out', value: 'timeout' },
  { label: 'Rate limited', value: 'rate_limited' },
  { label: 'Quota blocked', value: 'quota_blocked' },
]

const processingCount = computed(() =>
  (logs.value?.items || []).filter(item => item.status === 'processing').length,
)
const isDetailProcessing = computed(() => {
  if (!selected.value) return false
  if (detail.value?.is_processing !== undefined) return detail.value.is_processing
  if (detail.value?.status) return detail.value.status === 'processing'
  return selected.value.status === 'processing'
})
const effectiveDetailStatus = computed(() =>
  detail.value?.status || selected.value?.status || 'unknown',
)
const detailStartedAt = computed(() =>
  detail.value?.started_at || selected.value?.created_at || null,
)
const detailFinishedAt = computed(() =>
  isDetailProcessing.value ? null : (detail.value?.finished_at || null),
)

function liveElapsedMs(startedIso: string | null | undefined, fallbackMs: number | null | undefined): number | null {
  if (startedIso) {
    const parsed = Date.parse(startedIso)
    if (!Number.isNaN(parsed)) {
      return Math.max(0, nowTick.value - parsed)
    }
  }
  return fallbackMs ?? null
}

function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—'
  if (ms < 1000) return `${Math.round(ms)} ms`
  const secs = ms / 1000
  if (secs < 60) return `${secs.toFixed(1)} s`
  const mins = Math.floor(secs / 60)
  const rem = Math.round(secs % 60)
  return `${mins}m ${rem}s`
}

function formatOffset(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return ''
  return `+${formatDuration(ms)}`
}

function statusBadgeColor(log: AiGenerationLogItem) {
  if (log.cache_hit || log.status === 'processing') return 'info'
  if (log.status === 'succeeded') return 'success'
  if (['quota_blocked', 'rate_limited'].includes(log.status)) return 'warning'
  return 'error'
}

function eventDotClass(level: string) {
  if (level === 'success') return 'bg-emerald-500 ring-emerald-100 dark:ring-emerald-950'
  if (level === 'warning') return 'bg-amber-500 ring-amber-100 dark:ring-amber-950'
  if (level === 'error') return 'bg-rose-500 ring-rose-100 dark:ring-rose-950'
  return 'bg-sky-500 ring-sky-100 dark:ring-sky-950'
}

function displayProvider(log: AiGenerationLogItem) {
  const type = log.provider_type === 'openrouter' ? 'OpenRouter' : log.provider_type === 'localai' ? 'LocalAI' : log.provider_type === 'gemini' ? 'Gemini' : log.provider_type
  const name = log.provider_name || (log.ai_provider_id !== null ? `Provider #${log.ai_provider_id}` : 'Removed Provider')
  return type && type.toLowerCase() !== name.toLowerCase() ? `${name} · ${type}` : name
}

function displayStatus(status: string) {
  return statusItems.find(item => item.value === status)?.label || status.replaceAll('_', ' ')
}

function tokenCount(value: number | null) {
  return value === null ? '—' : value.toLocaleString()
}

async function loadLogs(silent = false) {
  const requestId = ++listRequest
  if (!silent) {
    loading.value = true
    listError.value = null
  }
  try {
    const result = await request<AiGenerationLogListResponse>('/api/v1/ai/history', {
      query: {
        page: page.value,
        page_size: pageSize,
        website_id: uiStore.selectedWebsiteId ?? undefined,
        provider_id: providerFilter.value === 'all' ? undefined : Number(providerFilter.value),
        task_type: taskFilter.value === 'all' ? undefined : taskFilter.value,
        status: statusFilter.value === 'all' ? undefined : statusFilter.value,
        model_search: modelSearch.value.trim() || undefined,
      },
    })
    if (requestId === listRequest) {
      logs.value = result
      if (selected.value) {
        const refreshed = result.items.find(item => item.id === selected.value?.id)
        if (refreshed) selected.value = { ...selected.value, ...refreshed }
      }
    }
  }
  catch (err) {
    if (requestId === listRequest && !silent) listError.value = extractErrorMessage(err, 'Could not load prompt logs.')
  }
  finally {
    if (requestId === listRequest && !silent) loading.value = false
  }
}

function applyFilters() {
  page.value = 1
  void loadLogs()
}

function goToPage(nextPage: number) {
  page.value = nextPage
  void loadLogs()
}

function syncRowFromDetail(logId: number, result: AiPromptLogDetail) {
  const patch: Partial<AiGenerationLogItem> = {}
  if (result.status) patch.status = result.status
  if (result.latency_ms !== undefined) patch.latency_ms = result.latency_ms
  if (result.estimated_input_tokens !== undefined) patch.estimated_input_tokens = result.estimated_input_tokens
  if (result.measured_input_tokens !== undefined) patch.measured_input_tokens = result.measured_input_tokens
  if (result.measured_output_tokens !== undefined) patch.measured_output_tokens = result.measured_output_tokens
  if (result.total_measured_tokens !== undefined) patch.total_measured_tokens = result.total_measured_tokens
  if (result.error_code !== undefined) patch.error_code = result.error_code
  if (result.error_message !== undefined) patch.error_message = result.error_message
  if (selected.value?.id === logId) {
    selected.value = { ...selected.value, ...patch }
  }
  if (logs.value) {
    logs.value = {
      ...logs.value,
      items: logs.value.items.map(item => (item.id === logId ? { ...item, ...patch } : item)),
    }
  }
}

async function fetchLogDetail(logId: number, silent = false) {
  const requestId = ++detailRequest
  if (silent) {
    detailRefreshing.value = true
  }
  else {
    detailLoading.value = true
    detailError.value = null
  }
  try {
    const result = await request<AiPromptLogDetail>(`/api/v1/ai/prompt-logs/${logId}`)
    if (requestId === detailRequest) {
      detail.value = result
      syncRowFromDetail(logId, result)
      nowTick.value = Date.now()
    }
  }
  catch (err) {
    if (requestId === detailRequest && !silent) {
      detailError.value = extractErrorMessage(err, 'Could not open the exchange.')
    }
  }
  finally {
    if (requestId === detailRequest) {
      detailLoading.value = false
      detailRefreshing.value = false
    }
  }
}

async function openLog(log: AiGenerationLogItem) {
  selected.value = log
  detail.value = null
  detailError.value = null
  detailOpen.value = true
  nowTick.value = Date.now()
  await fetchLogDetail(log.id, false)
}

function stopTimers() {
  if (listPollTimer) {
    clearInterval(listPollTimer)
    listPollTimer = null
  }
  if (detailPollTimer) {
    clearInterval(detailPollTimer)
    detailPollTimer = null
  }
  if (clockTimer) {
    clearInterval(clockTimer)
    clockTimer = null
  }
}

watch([processingCount, detailOpen, isDetailProcessing], ([count, open, modalBusy]) => {
  if (count > 0 && !listPollTimer) {
    listPollTimer = setInterval(() => {
      void loadLogs(true)
    }, 3000)
  }
  else if (count === 0 && listPollTimer) {
    clearInterval(listPollTimer)
    listPollTimer = null
  }

  if (open && modalBusy && selected.value && !detailPollTimer) {
    detailPollTimer = setInterval(() => {
      if (selected.value) void fetchLogDetail(selected.value.id, true)
    }, 2000)
  }
  else if ((!open || !modalBusy) && detailPollTimer) {
    clearInterval(detailPollTimer)
    detailPollTimer = null
  }

  const needsClock = count > 0 || (open && modalBusy)
  if (needsClock && !clockTimer) {
    clockTimer = setInterval(() => {
      nowTick.value = Date.now()
    }, 1000)
  }
  else if (!needsClock && clockTimer) {
    clearInterval(clockTimer)
    clockTimer = null
  }
})

watch([providerFilter, taskFilter, statusFilter, () => uiStore.selectedWebsiteId], applyFilters)
watch(detailOpen, (open) => {
  if (!open) {
    detailRequest++
    detail.value = null
    selected.value = null
  }
})
onMounted(async () => {
  void loadLogs()
  try {
    providers.value = await request<AiProviderItem[]>('/api/v1/ai/providers')
  }
  catch {
    // The history remains available if the provider filter cannot be populated.
  }
})
onBeforeUnmount(stopTimers)
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold text-slate-900 dark:text-slate-100">Prompt Logs</h1>
        <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
          Review AI prompts and responses with model, token usage, and request status.
        </p>
      </div>
      <div class="flex items-center gap-2">
        <UBadge v-if="processingCount > 0" color="info" variant="subtle" size="sm" class="inline-flex items-center gap-1.5">
          <Loader2 class="h-3 w-3 animate-spin" />
          {{ processingCount }} processing · auto-refreshing
        </UBadge>
        <UButton color="neutral" variant="outline" size="sm" :loading="loading" @click="loadLogs(false)">
          <RefreshCw class="h-3.5 w-3.5" /> Refresh
        </UButton>
      </div>
    </div>

    <form class="flex flex-wrap items-end gap-3 rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900" @submit.prevent="applyFilters">
      <UFormField label="Search model" class="min-w-44 flex-1">
        <UInput v-model="modelSearch" placeholder="e.g. qwen or gemini" :maxlength="120" class="w-full" />
      </UFormField>
      <UFormField label="Provider" class="w-40">
        <USelect v-model="providerFilter" :items="providerItems" class="w-full" />
      </UFormField>
      <UFormField label="Task" class="w-40">
        <USelect v-model="taskFilter" :items="taskItems" class="w-full" />
      </UFormField>
      <UFormField label="Status" class="w-36">
        <USelect v-model="statusFilter" :items="statusItems" class="w-full" />
      </UFormField>
      <UButton type="submit" size="sm">Apply</UButton>
    </form>

    <AppErrorState v-if="listError && !loading" title="Could not load logs" :message="listError" retryable @retry="loadLogs(false)" />
    <div v-else class="rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
      <div v-if="loading" class="space-y-3 p-4">
        <USkeleton v-for="index in 6" :key="index" class="h-8 w-full" />
      </div>
      <div v-else-if="!logs?.items.length" class="p-6">
        <AppEmptyState title="No matching prompt logs" description="Try clearing a filter or run an AI task to create an exchange." />
      </div>
      <template v-else>
        <div class="overflow-x-auto">
          <table class="min-w-full divide-y divide-slate-200 text-left text-xs dark:divide-slate-800">
            <thead class="bg-slate-50 text-slate-500 dark:bg-slate-950/60 dark:text-slate-400">
              <tr>
                <th v-for="heading in ['Timestamp', 'Provider / Model', 'Task / Website', 'Source page', 'Status', 'Input tokens', 'Output tokens', 'Total tokens', 'Latency', 'Exchange']" :key="heading" scope="col" class="px-4 py-2.5 font-medium whitespace-nowrap">{{ heading }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100 dark:divide-slate-800/80">
              <tr v-for="log in logs.items" :key="log.id" class="hover:bg-slate-50/70 dark:hover:bg-slate-800/40">
                <td class="px-4 py-2.5 whitespace-nowrap text-slate-500 dark:text-slate-400">{{ formatDateTime(log.created_at, timezone) }}</td>
                <td class="px-4 py-2.5">
                  <div>{{ displayProvider(log) }}</div>
                  <div class="font-mono text-slate-500 dark:text-slate-400">{{ log.model_name }}</div>
                </td>
                <td class="px-4 py-2.5">
                  <div>{{ taskLabels[log.task_type] || log.task_type.replaceAll('_', ' ') }}</div>
                  <NuxtLink
                    v-if="log.website_name && log.website_id"
                    :to="`/websites/${log.website_id}`"
                    class="text-slate-500 hover:text-teal-700 hover:underline dark:text-slate-400 dark:hover:text-teal-300"
                  >
                    {{ log.website_name }}
                  </NuxtLink>
                  <div v-else-if="log.website_name" class="text-slate-500 dark:text-slate-400">{{ log.website_name }}</div>
                </td>
                <td class="px-4 py-2.5 whitespace-nowrap font-mono">
                  <NuxtLink
                    v-if="log.source_page"
                    :to="log.source_page"
                    class="text-teal-700 hover:underline dark:text-teal-400"
                  >
                    {{ log.source_page }}
                  </NuxtLink>
                  <span v-else class="text-slate-400">—</span>
                </td>
                <td class="max-w-xs px-4 py-2.5">
                  <UBadge :color="statusBadgeColor(log)" variant="subtle" size="xs" class="inline-flex items-center gap-1">
                    <Loader2 v-if="log.status === 'processing'" class="h-3 w-3 animate-spin" />
                    {{ log.cache_hit ? 'Cache hit' : displayStatus(log.status) }}
                  </UBadge>
                  <p
                    v-if="log.error_message"
                    :title="log.error_message"
                    class="mt-1 line-clamp-2 text-[11px] leading-snug text-rose-700 dark:text-rose-400"
                  >
                    <span v-if="log.error_code" class="font-mono font-medium">{{ log.error_code }}: </span>{{ log.error_message }}
                  </p>
                </td>
                <td class="px-4 py-2.5 whitespace-nowrap tabular-nums">
                  {{ tokenCount(log.measured_input_tokens) }}
                  <span v-if="log.measured_input_tokens === null && log.estimated_input_tokens !== null" class="block text-slate-500 dark:text-slate-400">{{ tokenCount(log.estimated_input_tokens) }} est.</span>
                </td>
                <td class="px-4 py-2.5 tabular-nums">{{ tokenCount(log.measured_output_tokens) }}</td>
                <td class="px-4 py-2.5 tabular-nums">{{ tokenCount(log.total_measured_tokens) }}</td>
                <td class="px-4 py-2.5 whitespace-nowrap tabular-nums">
                  <span v-if="log.status === 'processing'" class="text-sky-700 dark:text-sky-400">
                    {{ formatDuration(liveElapsedMs(log.created_at, log.latency_ms)) }}…
                  </span>
                  <span v-else>{{ log.latency_ms === null ? '—' : formatDuration(log.latency_ms) }}</span>
                </td>
                <td class="px-4 py-2.5">
                  <UButton color="neutral" variant="outline" size="xs" :aria-label="`View AI exchange ${log.id}`" @click="openLog(log)">View</UButton>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="flex items-center justify-between gap-3 border-t border-slate-200 px-4 py-3 text-xs text-slate-500 dark:border-slate-800 dark:text-slate-400">
          <span>Page {{ page }} of {{ logs.meta.total_pages }} · {{ logs.meta.total_items }} entries</span>
          <div class="flex gap-2">
            <UButton color="neutral" variant="outline" size="xs" :disabled="page <= 1" @click="goToPage(page - 1)"><ChevronLeft class="h-3.5 w-3.5" /> Previous</UButton>
            <UButton color="neutral" variant="outline" size="xs" :disabled="page >= logs.meta.total_pages" @click="goToPage(page + 1)">Next <ChevronRight class="h-3.5 w-3.5" /></UButton>
          </div>
        </div>
      </template>
    </div>

    <UModal v-model:open="detailOpen" :title="selected ? `AI exchange #${selected.id}` : 'AI exchange'" :description="selected ? `${displayProvider(selected)} · ${selected.model_name}` : undefined" :ui="{ content: 'sm:max-w-4xl' }">
      <template #body>
        <div v-if="selected" class="space-y-4 text-sm">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <UBadge :color="statusBadgeColor({ ...selected, status: effectiveDetailStatus })" variant="subtle" size="sm" class="inline-flex items-center gap-1">
                <Loader2 v-if="isDetailProcessing" class="h-3 w-3 animate-spin" />
                {{ selected.cache_hit ? 'Cache hit' : displayStatus(effectiveDetailStatus) }}
              </UBadge>
              <span v-if="isDetailProcessing" class="text-xs text-sky-700 dark:text-sky-400">
                Running for {{ formatDuration(liveElapsedMs(detailStartedAt, detail?.elapsed_ms)) }} · updating every 2s
              </span>
            </div>
            <UButton color="neutral" variant="outline" size="xs" :loading="detailRefreshing" @click="fetchLogDetail(selected.id, true)">
              <RefreshCw class="h-3 w-3" /> Refresh log
            </UButton>
          </div>

          <UAlert
            v-if="isDetailProcessing"
            color="info"
            variant="subtle"
            title="AI process is still running"
            description="This prompt is currently being processed by the AI provider. Steps and the final response will appear automatically as they finish."
          />

          <dl class="grid grid-cols-2 gap-3 rounded-lg bg-slate-50 p-3 text-xs sm:grid-cols-4 dark:bg-slate-950/60">
            <div><dt class="text-slate-500 dark:text-slate-400">Status</dt><dd>{{ selected.cache_hit ? 'Cache hit' : displayStatus(effectiveDetailStatus) }}</dd></div>
            <div>
              <dt class="text-slate-500 dark:text-slate-400">Source page</dt>
              <dd class="font-mono">
                <NuxtLink
                  v-if="selected.source_page"
                  :to="selected.source_page"
                  class="text-teal-700 hover:underline dark:text-teal-400"
                  @click="detailOpen = false"
                >
                  {{ selected.source_page }}
                </NuxtLink>
                <span v-else>—</span>
              </dd>
            </div>
            <div><dt class="text-slate-500 dark:text-slate-400">Started</dt><dd>{{ detailStartedAt ? formatDateTime(detailStartedAt, timezone) : '—' }}</dd></div>
            <div><dt class="text-slate-500 dark:text-slate-400">Finished</dt><dd>{{ isDetailProcessing ? 'Still processing…' : (detailFinishedAt ? formatDateTime(detailFinishedAt, timezone) : '—') }}</dd></div>
            <div><dt class="text-slate-500 dark:text-slate-400">Estimated input</dt><dd>{{ tokenCount(selected.estimated_input_tokens) }}</dd></div>
            <div><dt class="text-slate-500 dark:text-slate-400">Measured input</dt><dd>{{ tokenCount(selected.measured_input_tokens) }}</dd></div>
            <div><dt class="text-slate-500 dark:text-slate-400">Measured output</dt><dd>{{ tokenCount(selected.measured_output_tokens) }}</dd></div>
            <div><dt class="text-slate-500 dark:text-slate-400">Measured total</dt><dd>{{ tokenCount(selected.total_measured_tokens) }}</dd></div>
            <div>
              <dt class="text-slate-500 dark:text-slate-400">{{ isDetailProcessing ? 'Elapsed' : 'Duration' }}</dt>
              <dd>{{ isDetailProcessing ? formatDuration(liveElapsedMs(detailStartedAt, detail?.elapsed_ms)) : formatDuration(detail?.latency_ms ?? selected.latency_ms ?? detail?.elapsed_ms) }}</dd>
            </div>
            <div><dt class="text-slate-500 dark:text-slate-400">Context</dt><dd>{{ selected.context_mode.replaceAll('_', ' ') }}</dd></div>
            <div v-if="selected.estimated_cost_usd !== null"><dt class="text-slate-500 dark:text-slate-400">Estimated cost</dt><dd>${{ selected.estimated_cost_usd }}</dd></div>
          </dl>

          <section v-if="detail?.events?.length" class="space-y-2">
            <h3 class="font-medium">Execution log (start to finish)</h3>
            <ol class="relative ml-2 space-y-3 border-l border-slate-200 pl-4 dark:border-slate-800">
              <li v-for="(ev, idx) in detail.events" :key="`${ev.timestamp}-${idx}`" class="relative text-xs">
                <span :class="['absolute -left-[21px] top-1 h-2.5 w-2.5 rounded-full ring-4', eventDotClass(ev.level)]" />
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-mono text-[11px] text-slate-500 dark:text-slate-400">{{ formatDateTime(ev.timestamp, timezone) }}</span>
                  <span v-if="ev.elapsed_ms !== null && ev.elapsed_ms !== undefined" class="font-mono text-[10px] text-slate-400">{{ formatOffset(ev.elapsed_ms) }}</span>
                  <UBadge color="neutral" variant="subtle" size="xs" class="font-mono">{{ ev.stage }}</UBadge>
                </div>
                <p class="mt-0.5 text-slate-800 dark:text-slate-200">{{ ev.message }}</p>
                <p v-if="ev.detail" class="mt-0.5 font-mono text-[11px] wrap-anywhere text-slate-500 dark:text-slate-400">{{ ev.detail }}</p>
              </li>
              <li v-if="isDetailProcessing" class="relative text-xs">
                <span class="absolute -left-[21px] top-1 h-2.5 w-2.5 animate-ping rounded-full bg-sky-500 opacity-75" />
                <span class="absolute -left-[21px] top-1 h-2.5 w-2.5 rounded-full bg-sky-500" />
                <p class="font-medium text-sky-700 dark:text-sky-400">Waiting for AI provider to respond…</p>
              </li>
            </ol>
          </section>

          <UAlert v-if="selected.error_message" color="error" :title="selected.error_code || 'AI request error'" :description="selected.error_message" />
          <section v-if="detail?.error_detail">
            <h3 class="mb-1 font-medium text-rose-700 dark:text-rose-400">Error trace &amp; details</h3>
            <pre class="max-h-56 overflow-auto rounded-lg border border-rose-200 bg-rose-50/70 p-3 text-xs wrap-anywhere whitespace-pre-wrap text-rose-900 dark:border-rose-900/60 dark:bg-rose-950/40 dark:text-rose-200">{{ detail.error_detail }}</pre>
          </section>
          <p v-if="selected.cache_hit" class="text-xs text-slate-500 dark:text-slate-400">ContentHub reused a saved response for this request.</p>
          <p v-if="selected.truncated_input" class="text-xs text-slate-500 dark:text-slate-400">{{ selected.truncation_note || 'The input context was shortened before generation.' }}</p>
          <USkeleton v-if="detailLoading" class="h-28 w-full" />
          <UAlert v-else-if="detailError" color="error" title="Could not load prompt text" :description="detailError" />
          <div v-else-if="detail?.capture_status === 'captured'" class="space-y-4">
            <p v-if="detail.truncated" class="text-xs text-amber-700 dark:text-amber-400">A long text field was shortened in this log.</p>
            <section v-if="detail.system_instruction">
              <h3 class="mb-1 font-medium">System instruction</h3>
              <pre class="max-h-48 overflow-auto rounded-lg bg-slate-50 p-3 text-xs wrap-anywhere whitespace-pre-wrap dark:bg-slate-950/60">{{ detail.system_instruction }}</pre>
            </section>
            <section>
              <h3 class="mb-1 font-medium">Prompt</h3>
              <pre class="max-h-64 overflow-auto rounded-lg bg-slate-50 p-3 text-xs wrap-anywhere whitespace-pre-wrap dark:bg-slate-950/60">{{ detail.user_prompt || 'Prompt unavailable.' }}</pre>
            </section>
            <section>
              <h3 class="mb-1 font-medium">{{ selected.cache_hit ? 'Cached result' : 'AI response' }}</h3>
              <pre class="max-h-72 overflow-auto rounded-lg bg-slate-50 p-3 text-xs wrap-anywhere whitespace-pre-wrap dark:bg-slate-950/60">{{ detail.response || (isDetailProcessing ? 'Waiting for AI response… (process is still running)' : 'No response text was captured.') }}</pre>
            </section>
          </div>
          <p v-else class="text-slate-500 dark:text-slate-400">
            {{ detail?.capture_status === 'unavailable' ? 'The stored exchange could not be decrypted.' : 'Prompt and response text were not captured for this entry.' }}
          </p>
        </div>
      </template>
    </UModal>
  </div>
</template>
