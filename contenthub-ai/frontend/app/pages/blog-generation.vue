<script setup lang="ts">
import {
  CalendarDays,
  Check,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Info,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from 'lucide-vue-next'
import { DateTime } from 'luxon'
import type { AutomationJob } from '~/types/automation'
import type {
  BlogBatchApproval,
  BlogGenerationRow,
  BlogGenerationWeek,
} from '~/types/blogGeneration'
import { automationStatuses } from '~/utils/automation'
import { buildCategoryFilterOptions, filterBlogRowsByCategory } from '~/utils/blogGeneration'
import { extractErrorMessage, humanizeCategory } from '~/utils/format'
import { publicHttpLink } from '~/utils/mediums'
import { getWeekBounds, PLANNER_TIMEZONE } from '~/utils/weeklyPlanner'

const route = useRoute()
const ui = useUiStore()
const toast = useToast()
const api = useBlogGenerationApi()
const automationApi = useAutomationApi()

const week = ref<BlogGenerationWeek | null>(null)
const selection = ref<DateTime>(getWeekBounds().monday)
const selectedCategoryId = ref<number>(0)
const loading = ref(false)
const generating = ref(false)
const approving = ref(false)
const approvalOpen = ref(false)
const approvalResult = ref<BlogBatchApproval | null>(null)
const errorMessage = ref('')
const auditRow = ref<BlogGenerationRow | null>(null)
const rejectedModalOpen = ref(false)

let sequence = 0
let poll: ReturnType<typeof setInterval> | undefined
let polling = false
let mounted = false

const websites = computed(() => ui.websitesCatalog)
const websiteId = computed({
  get: () => ui.selectedWebsiteId ?? websites.value.find(site => site.status === 'active')?.id ?? websites.value[0]?.id,
  set: (value: number | undefined) => ui.setWebsiteFilter(value ?? null),
})
const selectedWebsite = computed(() => websites.value.find(site => site.id === websiteId.value))
const selectedWeek = computed(() => getWeekBounds(selection.value))
const monday = computed(() => selectedWeek.value.monday.toISODate() ?? '')
const weekJobs = reactive<Record<string, Pick<AutomationJob, 'id' | 'status' | 'error' | 'dependency_reason'>>>({})
const workspaceKey = computed(() => `${websiteId.value}:${monday.value}`)
const job = computed(() => weekJobs[workspaceKey.value])
const jobActive = computed(() => job.value && ['pending', 'queued', 'running', 'scheduled', 'deferred'].includes(job.value.status))
const eligibleCount = computed(() => week.value?.articles.filter(article => article.eligible_for_approval).length ?? 0)
const pendingRows = computed(() => week.value?.articles.some(article =>
  ['planned', 'generating', 'scheduled', 'publishing', 'deferred'].includes(article.status),
))

const categoryOptions = computed(() =>
  buildCategoryFilterOptions(week.value?.available_categories ?? [], week.value?.articles ?? []),
)

const allRows = computed(() => week.value?.articles.map(article => ({
  ...article,
  ...scheduleLabel(article),
  publicUrl: publicHttpLink(article.published_url),
  generationStatus: article.status === 'awaiting_source_update' ? article.status : article.generation_status,
  publishStatus: article.status === 'cancelled' || (article.status === 'deferred' && article.scheduled_at)
    ? article.status
    : article.publishing_status,
  publishingError: article.status === 'failed' || article.status === 'cancelled'
    ? article.error_message
    : null,
})) ?? [])

const rows = computed(() => filterBlogRowsByCategory(allRows.value, selectedCategoryId.value))

const counts = computed(() => [
  { label: 'Active categories', count: week.value?.active_category_count },
  { label: 'Planned articles', count: week.value?.planned_article_count },
  { label: 'Pending approval', count: week.value?.pending_approval_count },
  { label: 'Scheduled', count: week.value?.scheduled_article_count },
  { label: 'Published', count: week.value?.published_article_count },
])

function chooseWeek(value: string | number | null) {
  if (typeof value !== 'string' || !value) return
  const date = DateTime.fromISO(value, { zone: PLANNER_TIMEZONE })
  if (date.isValid) selection.value = date.startOf('week')
}

function changeWeek(offset: number) {
  selection.value = selectedWeek.value.monday.plus({ weeks: offset })
}

function scheduleLabel(row: BlogGenerationRow) {
  const timezone = week.value?.timezone ?? PLANNER_TIMEZONE
  const planned = DateTime.fromISO(row.planned_at, { zone: 'utc' }).setZone(timezone)
  const scheduled = DateTime.fromISO(row.scheduled_at || row.planned_at, { zone: 'utc' }).setZone(timezone)
  return {
    plannedDate: planned.isValid ? planned.toFormat('EEE, MMM d') : '—',
    publicationTime: scheduled.isValid ? scheduled.toFormat('h:mm a') : '—',
    rescheduledDate: scheduled.isValid && !scheduled.hasSame(planned, 'day')
      ? scheduled.toFormat('EEE, MMM d')
      : '',
  }
}

function statusColor(status: string) {
  if (['published', 'approved', 'passed', 'valid', 'indexed', 'used', 'completed'].includes(status)) return 'success'
  if (['failed', 'invalid', 'rejected'].includes(status)) return 'error'
  if (['needs_review', 'awaiting_source_update', 'blocked', 'pending_approval', 'pending_review', 'deferred', 'ready_for_manual_posting'].includes(status)) return 'warning'
  if (['generating', 'queued', 'scheduled', 'publishing'].includes(status)) return 'info'
  return 'neutral'
}

async function loadWeek(options: { background?: boolean } = {}) {
  const siteId = websiteId.value
  if (!siteId || !monday.value) return
  const current = ++sequence
  if (!options.background) {
    loading.value = true
    errorMessage.value = ''
  }
  try {
    const response = await api.getWeek(siteId, monday.value)
    if (current === sequence) {
      week.value = response
      errorMessage.value = ''
    }
  }
  catch (error) {
    if (current === sequence && !options.background) {
      errorMessage.value = extractErrorMessage(error, 'Could not load this weekly plan.')
    }
  }
  finally {
    if (current === sequence) loading.value = false
  }
}

async function refreshActiveWork() {
  if (loading.value || generating.value || approving.value || polling || document.hidden) return
  polling = true
  const key = workspaceKey.value
  try {
    const activeJob = jobActive.value ? job.value : undefined
    if (activeJob) {
      try {
        weekJobs[key] = await automationApi.getJob(activeJob.id)
      }
      catch {
        // The workspace refresh can still show the articles created by the worker.
      }
    }
    if (key === workspaceKey.value) await loadWeek({ background: true })
  }
  finally {
    polling = false
  }
}

async function generateWeek() {
  const siteId = websiteId.value
  if (!siteId || generating.value || jobActive.value) return
  const key = workspaceKey.value
  generating.value = true
  try {
    const result = await api.generateWeek(siteId, monday.value)
    weekJobs[key] = { ...result, error: null, dependency_reason: null }
    if (key === workspaceKey.value) {
      toast.add({ title: 'Weekly generation requested', color: 'info' })
      await loadWeek()
    }
  }
  catch (error) {
    toast.add({ title: 'Could not start generation', description: extractErrorMessage(error), color: 'error' })
  }
  finally {
    generating.value = false
  }
}

async function approveWeek() {
  const siteId = websiteId.value
  if (!siteId || approving.value) return
  const key = workspaceKey.value
  approving.value = true
  try {
    const result = await api.approveWeek(siteId, monday.value)
    approvalOpen.value = false
    if (key === workspaceKey.value) {
      approvalResult.value = result
      await loadWeek()
    }
  }
  catch (error) {
    toast.add({ title: 'Could not approve articles', description: extractErrorMessage(error), color: 'error' })
  }
  finally {
    approving.value = false
  }
}

watch(websiteId, () => {
  selectedCategoryId.value = 0
})

watch([websiteId, monday], () => {
  sequence += 1
  loading.value = false
  week.value = null
  approvalOpen.value = false
  approvalResult.value = null
  auditRow.value = null
  rejectedModalOpen.value = false
  errorMessage.value = ''
  void loadWeek()
}, { immediate: true })

onMounted(async () => {
  mounted = true
  if (!ui.filtersLoaded) await ui.refreshGlobalSelectors()
  if (!mounted) return
  const querySite = Number(route.query.website_id)
  if (websites.value.some(site => site.id === querySite)) websiteId.value = querySite
  if (typeof route.query.week === 'string') chooseWeek(route.query.week)
  window.addEventListener('focus', refreshActiveWork)
  poll = setInterval(() => {
    if (jobActive.value || pendingRows.value || monday.value === getWeekBounds().monday.toISODate()) {
      void refreshActiveWork()
    }
  }, 20_000)
})

onBeforeUnmount(() => {
  mounted = false
  sequence += 1
  clearInterval(poll)
  window.removeEventListener('focus', refreshActiveWork)
})
</script>

<template>
  <div class="space-y-5">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <h1 class="text-2xl font-semibold">Blog Generation</h1>
      <div class="flex flex-wrap gap-2">
        <UButton
          v-if="week?.rejected_candidates?.length"
          color="neutral"
          variant="outline"
          @click="rejectedModalOpen = true"
        >
          <ShieldAlert class="size-4" /> Keyword Research Audit ({{ week.rejected_candidates.length }} rejected)
        </UButton>
        <UButton
          color="neutral"
          variant="outline"
          :disabled="!selectedWebsite || loading || !eligibleCount || generating"
          :loading="approving"
          @click="approvalOpen = true"
        >
          <Check class="size-4" /> Approve All Eligible Articles{{ eligibleCount ? ` (${eligibleCount})` : '' }}
        </UButton>
        <UButton
          :disabled="!selectedWebsite || selectedWebsite.status !== 'active' || approving || Boolean(jobActive)"
          :loading="generating"
          @click="generateWeek"
        >
          <Sparkles class="size-4" /> Generate Weekly Blogs
        </UButton>
      </div>
    </div>

    <div class="flex flex-wrap items-end gap-3 rounded-lg border border-default bg-default p-4">
      <UFormField label="Website" class="min-w-48 flex-1 sm:max-w-64">
        <USelect
          v-model="websiteId"
          :items="websites.map(site => ({ label: site.name, value: site.id }))"
          placeholder="Select a website"
          class="w-full"
        />
      </UFormField>
      <UFormField label="Category" class="min-w-44 sm:max-w-56">
        <USelect
          v-model="selectedCategoryId"
          :items="categoryOptions"
          class="w-full"
        />
      </UFormField>
      <UFormField label="Week" class="shrink-0">
        <div class="flex items-center gap-1.5">
          <UButton
            color="neutral" variant="outline" square aria-label="Previous week"
            @click="changeWeek(-1)"
          >
            <ChevronLeft class="size-4" />
          </UButton>
          <UInput type="date" :model-value="monday" aria-label="Date in the selected week" @update:model-value="chooseWeek" />
          <UButton
            color="neutral" variant="outline" square aria-label="Next week"
            @click="changeWeek(1)"
          >
            <ChevronRight class="size-4" />
          </UButton>
        </div>
      </UFormField>
      <p class="flex items-center gap-1.5 pb-2 text-sm text-muted">
        <CalendarDays class="size-4" /> {{ selectedWeek.dateRangeLabel }} · {{ week?.timezone ?? PLANNER_TIMEZONE }}
      </p>
      <div v-if="websiteId" class="flex flex-wrap gap-2 sm:ml-auto">
        <UButton
          color="neutral" variant="ghost"
          :to="{ path: `/websites/${websiteId}`, query: { tab: 'settings' }, hash: '#website-blog-generation' }"
        >
          Blog categories &amp; settings
        </UButton>
        <UButton
          color="neutral" variant="ghost" square aria-label="Refresh weekly articles"
          :loading="loading"
          @click="loadWeek()"
        >
          <RefreshCw class="size-4" />
        </UButton>
      </div>
    </div>

    <UAlert v-if="errorMessage" color="error" title="Could not load weekly articles" :description="errorMessage" />

    <UAlert
      v-if="week?.inventory_warning"
      color="warning"
      title="Website content inventory is incomplete"
    >
      <template #description>
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span>{{ week.inventory_warning }}</span>
          <NuxtLink
            v-if="websiteId"
            :to="{ path: `/websites/${websiteId}`, query: { tab: 'scanner' } }"
            class="font-medium underline"
          >
            Refresh website scan
          </NuxtLink>
        </div>
      </template>
    </UAlert>

    <UAlert
      v-if="job"
      :color="automationStatuses[job.status].color"
      :title="`Weekly generation · ${automationStatuses[job.status].label}`"
      :description="job.error || job.dependency_reason || undefined"
    />

    <UAlert
      v-if="approvalResult"
      :color="approvalResult.errors.length ? 'warning' : 'success'"
      :title="`${approvalResult.approved_count} approved · ${approvalResult.skipped_count} skipped`"
    >
      <template v-if="approvalResult.errors.length" #description>
        <ul class="mt-1 list-disc space-y-1 pl-4">
          <li v-for="(error, index) in approvalResult.errors" :key="index">{{ error }}</li>
        </ul>
      </template>
    </UAlert>

    <UAlert
      v-if="week?.shortage_count"
      color="warning"
      title="Insufficient unused keywords"
    >
      <template #description>
        <div class="space-y-1.5">
          <p>
            {{ week.shortage_count }} posting {{ week.shortage_count === 1 ? 'slot is' : 'slots are' }} open this week.
            Existing website keywords are not reused.
          </p>
          <ul v-if="week.shortage_reasons.length" class="list-disc space-y-1 pl-4">
            <li v-for="(reason, idx) in week.shortage_reasons" :key="idx">{{ reason }}</li>
          </ul>
          <div class="flex flex-wrap gap-3 pt-1">
            <NuxtLink
              v-if="websiteId && week.active_category_count === 0"
              :to="{ path: `/websites/${websiteId}`, query: { tab: 'settings' }, hash: '#website-blog-generation' }"
              class="font-medium underline"
            >
              Manage Blog Categories
            </NuxtLink>
            <button
              v-if="week.rejected_candidates.length"
              type="button"
              class="font-medium underline"
              @click="rejectedModalOpen = true"
            >
              View {{ week.rejected_candidates.length }} rejected keyword candidate(s)
            </button>
          </div>
        </div>
      </template>
    </UAlert>

    <dl class="grid grid-cols-2 gap-2 sm:grid-cols-5">
      <div v-for="metric in counts" :key="metric.label" class="rounded-lg border border-default bg-default p-3">
        <dt class="text-xs font-medium text-muted">{{ metric.label }}</dt>
        <dd class="mt-1 text-xl font-semibold tabular-nums">{{ metric.count ?? '—' }}</dd>
      </div>
    </dl>

    <section class="overflow-x-auto rounded-lg border border-default bg-default" aria-label="Weekly articles">
      <table v-if="rows.length" class="w-full min-w-[70rem] text-left text-xs">
        <thead class="border-b border-default bg-elevated/60 text-muted">
          <tr>
            <th scope="col" class="px-3 py-2.5 font-medium">Planned date</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Publication time</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Category</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Primary keyword</th>
            <th scope="col" class="px-3 py-2.5 font-medium">SEO title</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Blog title</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Generation</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Validation</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Approval</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Publishing</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Published URL</th>
            <th scope="col" class="px-3 py-2.5 font-medium">Google indexing</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-default">
          <tr v-for="row in rows" :key="row.id" class="hover:bg-elevated/45">
            <td class="whitespace-nowrap px-3 py-3">{{ row.plannedDate }}</td>
            <td class="whitespace-nowrap px-3 py-3">
              {{ row.publicationTime }}
              <span v-if="row.rescheduledDate" class="block text-muted">{{ row.rescheduledDate }}</span>
            </td>
            <td class="whitespace-nowrap px-3 py-3">
              <UBadge v-if="row.category_name" variant="soft" color="info">
                {{ row.category_name }}
              </UBadge>
              <span v-else class="text-muted">—</span>
            </td>
            <td class="min-w-32 px-3 py-3">
              <div class="flex items-start gap-1">
                <span>{{ row.primary_keyword }}</span>
                <button
                  v-if="row.selection_reason || row.research_audit"
                  type="button"
                  class="mt-0.5 shrink-0 text-muted hover:text-primary"
                  title="Inspect keyword selection & research audit"
                  @click="auditRow = row"
                >
                  <Info class="size-3.5" />
                </button>
              </div>
            </td>
            <td class="min-w-40 px-3 py-3">{{ row.seo_title || '—' }}</td>
            <td class="min-w-40 px-3 py-3">
              <NuxtLink
                v-if="row.article_id"
                :to="{ path: '/website-blogs', query: { website_id: websiteId, id: row.article_id, blog_week: monday } }"
                class="font-medium text-primary hover:underline focus-visible:underline"
              >
                {{ row.blog_title || 'Open article' }}
              </NuxtLink>
              <span v-else>{{ row.blog_title || '—' }}</span>
            </td>
            <td class="px-3 py-3">
              <UBadge variant="soft" :color="statusColor(row.generationStatus)">{{ humanizeCategory(row.generationStatus) }}</UBadge>
              <p v-if="row.error_message && !row.publishingError" class="mt-1 min-w-32 text-muted">{{ row.error_message }}</p>
              <p v-if="row.status === 'awaiting_source_update'" class="mt-1 text-muted">
                Refresh the schedule in <NuxtLink class="text-primary underline" to="/content-sources">Content Sources</NuxtLink>,
                then open the article to retry generation.
              </p>
            </td>
            <td class="px-3 py-3">
              <UBadge variant="soft" :color="statusColor(row.validation_status)">{{ humanizeCategory(row.validation_status) }}</UBadge>
            </td>
            <td class="px-3 py-3">
              <UBadge v-if="row.status !== 'cancelled'" variant="soft" :color="statusColor(row.approval_status)">
                {{ humanizeCategory(row.approval_status) }}
              </UBadge>
              <span v-else>—</span>
            </td>
            <td class="px-3 py-3">
              <UBadge class="whitespace-nowrap" variant="soft" :color="statusColor(row.publishStatus)">{{ humanizeCategory(row.publishStatus) }}</UBadge>
              <p v-if="row.publishingError" class="mt-1 min-w-32 text-muted">{{ row.publishingError }}</p>
            </td>
            <td class="px-3 py-3">
              <a
                v-if="row.publicUrl"
                :href="row.publicUrl"
                class="inline-flex max-w-40 items-center gap-1 text-primary hover:underline"
                target="_blank" rel="noopener noreferrer"
                :title="row.publicUrl"
              >
                <span class="truncate">{{ row.publicUrl }}</span><ExternalLink class="size-3 shrink-0" />
              </a>
              <span v-else>—</span>
            </td>
            <td class="px-3 py-3">
              <UBadge v-if="row.google_index_status" variant="soft" :color="statusColor(row.google_index_status)">
                {{ humanizeCategory(row.google_index_status) }}
              </UBadge>
              <span v-else>—</span>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="p-8 text-center text-sm text-muted" role="status">
        {{
          loading || !ui.filtersLoaded
            ? 'Loading weekly articles…'
            : !websiteId
              ? 'Select a registered website.'
              : selectedCategoryId && allRows.length
                ? 'No planned articles match the selected category.'
                : 'No articles planned for this week.'
        }}
      </p>
    </section>

    <!-- Keyword Selection Audit Modal (per row) -->
    <UModal
      :open="Boolean(auditRow)"
      title="Keyword Selection Audit"
      @update:open="open => { if (!open) auditRow = null }"
    >
      <template #body>
        <div v-if="auditRow" class="space-y-4 text-sm">
          <div class="grid gap-2 sm:grid-cols-2">
            <div>
              <p class="text-xs text-muted">Primary Keyword</p>
              <p class="font-medium">{{ auditRow.primary_keyword }}</p>
            </div>
            <div>
              <p class="text-xs text-muted">Selected Category</p>
              <p class="font-medium">{{ auditRow.category_name || '—' }}</p>
            </div>
            <div v-if="auditRow.research_audit?.topic">
              <p class="text-xs text-muted">Topic</p>
              <p>{{ auditRow.research_audit.topic }}</p>
            </div>
            <div>
              <p class="text-xs text-muted">Research Provider</p>
              <p>{{ auditRow.research_audit?.research_provider || 'localai' }} (Gemini not used for keyword research)</p>
            </div>
          </div>

          <div v-if="auditRow.selection_reason" class="rounded-lg border border-success/30 bg-success/5 p-3">
            <p class="text-xs font-semibold text-success">Why Selected</p>
            <p class="mt-1 text-xs">{{ auditRow.selection_reason }}</p>
          </div>

          <div v-if="auditRow.research_audit?.supporting_keywords?.length">
            <p class="text-xs font-medium text-muted">Supporting Keywords</p>
            <div class="mt-1.5 flex flex-wrap gap-1.5">
              <UBadge
                v-for="kw in auditRow.research_audit.supporting_keywords"
                :key="kw"
                variant="soft"
                color="neutral"
              >
                {{ kw }}
              </UBadge>
            </div>
          </div>

          <div v-if="auditRow.research_audit?.reference_urls?.length">
            <p class="text-xs font-medium text-muted">Authorized Research References</p>
            <ul class="mt-1 space-y-1 text-xs">
              <li v-for="url in auditRow.research_audit.reference_urls" :key="url">
                <a :href="url" target="_blank" rel="noopener noreferrer" class="text-primary hover:underline">
                  {{ url }}
                </a>
              </li>
            </ul>
          </div>

          <div v-if="auditRow.research_audit?.rejected_candidates?.length">
            <p class="text-xs font-medium text-muted">Rejected Candidates Prior to Selection</p>
            <ul class="mt-1.5 divide-y divide-default rounded-lg border border-default text-xs">
              <li
                v-for="(rej, idx) in auditRow.research_audit.rejected_candidates"
                :key="idx"
                class="space-y-0.5 px-3 py-2"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-medium">{{ rej.primary_keyword }}</span>
                  <UBadge v-if="rej.category_name" variant="soft" color="neutral" size="xs">
                    {{ rej.category_name }}
                  </UBadge>
                </div>
                <p class="text-muted">{{ rej.reason }}</p>
              </li>
            </ul>
          </div>
        </div>
      </template>
      <template #footer>
        <div class="flex justify-end">
          <UButton color="neutral" variant="outline" @click="auditRow = null">Close</UButton>
        </div>
      </template>
    </UModal>

    <!-- Week-level Rejected Candidates Audit Modal -->
    <UModal v-model:open="rejectedModalOpen" title="Weekly Keyword Research Rejections">
      <template #body>
        <div class="space-y-3 text-xs">
          <p class="text-muted">
            Candidates returned by LocalAI that were rejected to prevent duplicate primary keywords,
            overlapping topics, banned words, or title rule violations.
          </p>
          <ul
            v-if="week?.rejected_candidates?.length"
            class="max-h-96 divide-y divide-default overflow-y-auto rounded-lg border border-default"
          >
            <li
              v-for="(rej, idx) in week.rejected_candidates"
              :key="idx"
              class="space-y-1 px-3 py-2.5"
            >
              <div class="flex flex-wrap items-center justify-between gap-2">
                <span class="font-medium">{{ rej.primary_keyword }}</span>
                <div class="flex items-center gap-1.5">
                  <UBadge v-if="rej.category_name" variant="soft" color="info" size="xs">
                    {{ rej.category_name }}
                  </UBadge>
                  <UBadge v-if="rej.similarity_score" variant="soft" color="warning" size="xs">
                    {{ Math.round(rej.similarity_score) }}% match
                  </UBadge>
                </div>
              </div>
              <p class="text-muted">{{ rej.reason }}</p>
            </li>
          </ul>
          <p v-else class="text-center text-muted py-4">No rejected keyword candidates recorded for this week.</p>
        </div>
      </template>
      <template #footer>
        <div class="flex justify-end">
          <UButton color="neutral" variant="outline" @click="rejectedModalOpen = false">Close</UButton>
        </div>
      </template>
    </UModal>

    <AppConfirmDialog
      v-model:open="approvalOpen"
      title="Approve eligible articles?"
      :description="`Approve ${eligibleCount} ${eligibleCount === 1 ? 'article' : 'articles'} for the selected week. Connected articles will be scheduled for the saved times.`"
      confirm-label="Approve articles"
      :loading="approving"
      @confirm="approveWeek"
    />
  </div>
</template>
