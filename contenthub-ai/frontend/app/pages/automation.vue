<script setup lang="ts">
import { Pause, Play, RefreshCw } from 'lucide-vue-next'
import type {
  AutomationJob,
  AutomationJobAction,
  AutomationJobStatus,
  AutomationKind,
  AutomationRule,
  AutomationRuleInput,
  AutomationSettings,
} from '~/types/automation'
import {
  automationLabels,
  automationTarget,
  automationStatuses,
  dateBoundary,
  describeSchedule,
  getRuleInput,
  jobStatuses,
  summarizeResult,
} from '~/utils/automation'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

const api = useAutomationApi()
const toast = useToast()
const timezone = useRuntimeConfig().public.defaultTimezone || 'Asia/Manila'

const tab = ref<'schedules' | 'queue' | 'history'>('schedules')
const settings = ref<AutomationSettings | null>(null)
const rules = ref<AutomationRule[]>([])
const jobs = ref<AutomationJob[]>([])
const page = ref(1)
const pageSize = 20
const totalJobs = ref(0)
const loadingSettings = ref(false)
const loadingRules = ref(false)
const loadingJobs = ref(false)
const settingsError = ref('')
const rulesError = ref('')
const jobsError = ref('')
const command = ref<string | null>(null)

const selectedRule = ref<AutomationRule | null>(null)
const scheduleOpen = ref(false)
const scheduleError = ref('')
const selectedJob = ref<AutomationJob | null>(null)
const jobOpen = ref(false)
const jobError = ref('')
const filterError = ref('')

function emptyFilters() {
  return {
    kind: '' as AutomationKind | '',
    status: '' as AutomationJobStatus | '',
    search: '',
    from: '',
    to: '',
  }
}

const filters = ref(emptyFilters())
const applied = ref(emptyFilters())
const kinds = Object.entries(automationLabels)
const busy = computed(() => command.value !== null)
const canDryRun = computed(() => settings.value?.managed === true)

let rulesVersion = 0
let jobsVersion = 0
let jobDetailsVersion = 0
let refreshTimer: ReturnType<typeof setInterval> | undefined

const scopes = { website: 'All eligible websites', source: 'Shared source resource', medium: 'Shared medium resource', global: 'Global system task' }
const statuses = computed(() => jobStatuses.filter(status =>
  ['running', 'pending', 'scheduled', 'queued', 'deferred'].includes(status) === (tab.value === 'queue'),
))

function displayDate(value: string | null, zone = timezone) {
  return value ? formatDateTime(value, zone) : '—'
}

function canRun(rule: AutomationRule) {
  return !!settings.value?.managed && !settings.value.paused && rule.enabled && rule.readiness.ready && !rule.review_reason
}

async function loadSettings() {
  if (loadingSettings.value || command.value === 'settings') return
  loadingSettings.value = true
  try {
    const response = await api.getSettings()
    if (command.value !== 'settings') settings.value = response
    settingsError.value = ''
  }
  catch (error) {
    settingsError.value = extractErrorMessage(error, 'Could not load automation settings.')
  }
  finally {
    loadingSettings.value = false
  }
}

async function loadRules() {
  const version = ++rulesVersion
  loadingRules.value = true
  try {
    const response = await api.listRules()
    if (version !== rulesVersion) return
    rules.value = response.items
    rulesError.value = ''
  }
  catch (error) {
    if (version === rulesVersion) {
      rulesError.value = extractErrorMessage(error, 'Could not load automation schedules.')
    }
  }
  finally {
    if (version === rulesVersion) loadingRules.value = false
  }
}

async function loadJobs() {
  const version = ++jobsVersion
  const filter = applied.value
  loadingJobs.value = true
  try {
    const response = await api.listJobs({
      view: tab.value,
      kind: filter.kind || undefined,
      status: filter.status || undefined,
      search: filter.search || undefined,
      date_from: dateBoundary(filter.from, false, timezone),
      date_to: dateBoundary(filter.to, true, timezone),
      page: page.value,
      page_size: pageSize,
    })
    if (version !== jobsVersion) return
    jobs.value = response.items
    totalJobs.value = response.meta.total_items
    jobsError.value = ''
  }
  catch (error) {
    if (version === jobsVersion) {
      jobsError.value = extractErrorMessage(error, 'Could not load automation jobs.')
    }
  }
  finally {
    if (version === jobsVersion) loadingJobs.value = false
  }
}

async function loadJobDetails() {
  const id = selectedJob.value?.id
  if (!jobOpen.value || id === undefined || command.value === 'job') return
  const version = ++jobDetailsVersion
  try {
    const response = await api.getJob(id)
    if (version === jobDetailsVersion && jobOpen.value && selectedJob.value?.id === id) {
      selectedJob.value = { ...response, website_name: selectedJob.value.website_name }
      jobError.value = ''
    }
  }
  catch (error) {
    if (version === jobDetailsVersion && jobOpen.value && selectedJob.value?.id === id) {
      jobError.value = extractErrorMessage(error, 'Could not refresh job details.')
    }
  }
}

async function refresh() {
  await Promise.all([
    loadSettings(),
    tab.value === 'schedules' ? loadRules() : loadJobs(),
    loadJobDetails(),
  ])
}

function applyFilters() {
  const { from, to, search } = filters.value
  if (from && to && from > to) {
    filterError.value = 'The end date must be on or after the start date.'
    return
  }
  filterError.value = ''
  applied.value = { ...filters.value, search: search.trim() }
  if (page.value === 1) void loadJobs()
  else page.value = 1
}

function clearFilters() {
  filters.value = emptyFilters()
  applyFilters()
}

async function toggleEmergencyPause() {
  if (!settings.value || busy.value) return
  command.value = 'settings'
  try {
    settings.value = await api.setPaused(!settings.value.paused)
    settingsError.value = ''
    toast.add({
      title: settings.value.paused ? 'Automation paused' : 'Automation resumed',
      color: settings.value.paused ? 'warning' : 'success',
    })
    if (tab.value === 'schedules') await loadRules()
  }
  catch (error) {
    settingsError.value = extractErrorMessage(error, 'Could not update the emergency pause.')
  }
  finally {
    command.value = null
  }
}

function editRule(rule: AutomationRule) {
  selectedRule.value = rule
  scheduleError.value = ''
  scheduleOpen.value = true
}

async function saveSchedule(input: AutomationRuleInput) {
  const rule = selectedRule.value
  if (!rule || busy.value) return
  command.value = 'schedule'
  scheduleError.value = ''
  try {
    await api.saveRule(rule.kind, input)
    scheduleOpen.value = false
    await loadRules()
    toast.add({ title: 'Schedule saved', color: 'success' })
  }
  catch (error) {
    scheduleError.value = extractErrorMessage(error, 'Could not save this schedule.')
  }
  finally {
    command.value = null
  }
}

async function toggleRule(rule: AutomationRule) {
  if (busy.value || (!rule.enabled && !rule.readiness.ready)) return
  if (rule.approval_required && !window.confirm(
    `Have you verified ${rule.label} and approved unattended execution for all eligible websites?`,
  )) return
  command.value = `toggle:${rule.kind}`
  try {
    await api.saveRule(rule.kind, { ...getRuleInput(rule), enabled: !rule.enabled }, rule.approval_required)
    await loadRules()
    toast.add({ title: rule.enabled ? 'Automation disabled' : 'Automation enabled', color: 'success' })
  }
  catch (error) {
    toast.add({
      title: 'Could not update automation',
      description: extractErrorMessage(error, 'The automation setting was not saved.'),
      color: 'error',
    })
  }
  finally {
    command.value = null
  }
}

function openJob(job: AutomationJob) {
  selectedJob.value = job
  jobError.value = ''
  jobOpen.value = true
  void loadJobDetails()
}

async function runRule(rule: AutomationRule, dryRun: boolean) {
  if (busy.value || (dryRun ? !canDryRun.value : !canRun(rule))) return
  command.value = `run:${rule.kind}`
  try {
    const { queued } = await api.runRule(rule.kind, dryRun)
    filters.value = emptyFilters()
    applied.value = emptyFilters()
    page.value = 1
    tab.value = 'queue'
    notifyQueued(queued)
  }
  catch (error) {
    toast.add({
      title: dryRun ? 'Could not request a dry run' : 'Could not start this automation',
      description: extractErrorMessage(error, 'The job could not be created.'),
      color: 'error',
    })
  }
  finally {
    command.value = null
  }
}

function notifyQueued(count: number) {
  toast.add({
    title: count ? `${count} job${count === 1 ? '' : 's'} queued` : 'No new jobs. Check active work and target eligibility.',
    color: count ? 'success' : 'info',
  })
}

async function runDue() {
  if (busy.value) return
  command.value = 'due'
  try {
    const { queued } = await api.runDue()
    notifyQueued(queued)
    if (tab.value === 'queue') await loadJobs()
    else tab.value = 'queue'
  }
  catch (error) {
    toast.add({ title: extractErrorMessage(error, 'Could not queue due tasks.'), color: 'error' })
  }
  finally {
    command.value = null
  }
}

async function changeJob(action: AutomationJobAction) {
  const job = selectedJob.value
  if (!job || busy.value) return
  command.value = 'job'
  jobDetailsVersion++
  jobError.value = ''
  try {
    selectedJob.value = { ...await api.changeJob(job.id, action), website_name: job.website_name }
    await loadJobs()
  }
  catch (error) {
    jobError.value = extractErrorMessage(error, 'Could not update this job.')
  }
  finally {
    command.value = null
  }
}

watch(tab, (activeTab) => {
  jobsVersion++
  jobs.value = []
  totalJobs.value = 0
  filters.value = emptyFilters()
  applied.value = emptyFilters()
  filterError.value = ''
  if (activeTab === 'schedules') void loadRules()
  else if (page.value === 1) void loadJobs()
  else page.value = 1
})

watch(page, () => {
  if (tab.value !== 'schedules') void loadJobs()
})

onMounted(() => {
  void refresh()
  refreshTimer = setInterval(() => {
    if (document.visibilityState !== 'visible' || busy.value) return
    void loadSettings()
    if (tab.value !== 'schedules' && !loadingJobs.value) void loadJobs()
    if (tab.value === 'schedules' && !loadingRules.value) void loadRules()
    void loadJobDetails()
  }, 15_000)
})

onUnmounted(() => {
  clearInterval(refreshTimer)
  jobsVersion++
  rulesVersion++
  jobDetailsVersion++
})
</script>

<template>
  <div class="space-y-6">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold">Automation</h1>
        <p class="mt-1 text-sm text-muted">Each automation appears once here. Website-scoped tasks fan out across all eligible active websites, while shared resources run once.</p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <UButton size="sm" :loading="command === 'due'" :disabled="busy || !settings?.managed || settings.paused" @click="runDue">
          Run All Due Tasks
        </UButton>
        <UButton
          color="neutral"
          variant="outline"
          size="sm"
          :loading="loadingSettings || (tab === 'schedules' ? loadingRules : loadingJobs)"
          @click="refresh"
        >
          <RefreshCw aria-hidden="true" class="h-4 w-4" />
          Refresh
        </UButton>
        <UButton
          :color="settings?.paused ? 'primary' : 'warning'"
          variant="soft"
          size="sm"
          :disabled="!settings || busy || loadingSettings"
          :loading="command === 'settings'"
          @click="toggleEmergencyPause"
        >
          <Play v-if="settings?.paused" aria-hidden="true" class="h-4 w-4" />
          <Pause v-else aria-hidden="true" class="h-4 w-4" />
          {{ settings?.paused ? 'Resume Automation' : 'Pause Automation' }}
        </UButton>
      </div>
    </header>

    <AppErrorState
      v-if="settingsError"
      title="Automation settings unavailable"
      :message="settingsError"
      retryable
      @retry="loadSettings"
    />
    <UAlert
      v-if="settings && !settings.managed"
      color="warning"
      variant="soft"
      title="Managed automation is disabled"
      description="Enable managed mode in the deployment settings to queue jobs or dry runs."
    />
    <UAlert
      v-else-if="settings?.paused"
      color="warning"
      variant="soft"
      title="Automation paused"
      description="Live dispatch is paused. Queue a dry run to preview intended actions."
    />
    <dl v-if="settings" class="grid grid-cols-1 gap-3 rounded-lg border border-default bg-default p-4 text-sm sm:grid-cols-3">
      <div><dt class="text-muted">Last scheduler check</dt><dd>{{ displayDate(settings.scheduler_checked_at) }}</dd></div>
      <div>
        <dt class="text-muted">Worker</dt>
        <dd class="flex flex-wrap items-center gap-2">
          <UBadge :color="settings.worker_available ? 'success' : 'warning'" variant="soft">
            {{ settings.worker_available ? 'Available' : 'No recent heartbeat' }}
          </UBadge>
          <span>{{ displayDate(settings.worker_checked_at) }}</span>
        </dd>
      </div>
      <div><dt class="text-muted">Completed job history retention</dt><dd>{{ settings.retention_days }} days</dd></div>
    </dl>

    <div class="flex flex-wrap items-end justify-between gap-3 border-b border-default pb-3">
      <nav aria-label="Automation views" class="flex flex-wrap gap-1.5">
        <UButton
          v-for="view in [{ id: 'schedules', label: 'Schedules' }, { id: 'queue', label: 'View Execution Queue' }, { id: 'history', label: 'View Execution History' }] as const"
          :key="view.id"
          :aria-pressed="tab === view.id"
          :color="tab === view.id ? 'primary' : 'neutral'"
          :variant="tab === view.id ? 'soft' : 'ghost'"
          size="sm"
          @click="tab = view.id"
        >
          {{ view.label }}
        </UButton>
      </nav>
    </div>

    <section v-if="tab === 'schedules'" aria-label="Global automation schedules" class="space-y-3">
      <AppErrorState
        v-if="rulesError"
        title="Schedules unavailable"
        :message="rulesError"
        retryable
        @retry="loadRules"
      />
      <USkeleton v-else-if="loadingRules && !rules.length" class="h-48 rounded-lg" />
      <AppEmptyState v-else-if="!rules.length" title="No schedules returned" description="Refresh to check the automation catalog." />
      <div v-else class="overflow-x-auto rounded-lg border border-default bg-default">
        <table class="w-full text-left text-sm">
          <thead class="bg-elevated text-xs text-muted">
            <tr>
              <th v-for="heading in ['Order', 'Automation', 'Enabled', 'Frequency', 'Last run', 'Next run', 'Status', 'Actions']" :key="heading" scope="col" class="px-3 py-3">{{ heading }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="rule in rules" :key="rule.kind" class="border-t border-default">
              <td class="px-3 py-3 tabular-nums">{{ rule.priority }}</td>
              <th scope="row" class="min-w-44 px-3 py-3 font-medium">
                {{ rule.label }}
                <span class="block text-xs font-normal text-muted">{{ scopes[rule.scope] }}</span>
                <p v-if="['social_publish', 'article_publish', 'website_blog_publish'].includes(rule.kind)" class="mt-1 max-w-64 text-xs font-normal text-muted">
                  When enabled, the worker also checks approved posts on every poll and publishes them as they become due.
                </p>
                <p v-if="rule.notes" class="mt-1 max-w-64 break-words text-xs font-normal text-muted">{{ rule.notes }}</p>
                <p v-if="rule.review_reason" class="mt-1 max-w-64 text-xs text-warning">{{ rule.review_reason }}</p>
              </th>
              <td class="px-3 py-3">
                <USwitch :model-value="rule.enabled" :aria-label="`Enable ${rule.label}`"
                  :disabled="busy || !!rule.review_reason || (!rule.enabled && !rule.readiness.ready)"
                  @update:model-value="toggleRule(rule)" />
              </td>
              <td class="min-w-32 px-3 py-3">{{ describeSchedule(rule) }}<span class="block text-xs text-muted">{{ rule.timezone }}</span></td>
              <td class="min-w-32 px-3 py-3">{{ displayDate(rule.last_run_at, rule.timezone) }}</td>
              <td class="min-w-32 px-3 py-3">{{ displayDate(rule.next_run_at, rule.timezone) }}</td>
              <td class="px-3 py-3">
                <UBadge :color="automationStatuses[rule.status].color" variant="soft" size="sm">
                  {{ rule.review_reason ? 'Review required' : automationStatuses[rule.status].label }}
                </UBadge>
                <p v-if="rule.readiness.reason" class="mt-1 min-w-36 text-xs text-muted">{{ rule.readiness.reason }}</p>
              </td>
              <td class="min-w-44 px-3 py-3">
                <div class="flex flex-wrap gap-1">
                  <UButton size="xs" color="neutral" variant="outline" :disabled="busy" @click="editRule(rule)">{{ rule.review_reason ? 'Review' : 'Edit' }}</UButton>
                  <UButton size="xs" variant="soft" :disabled="busy || !canRun(rule)" @click="runRule(rule, false)">Run Now</UButton>
                  <UButton size="xs" color="neutral" variant="ghost" :disabled="busy || !canDryRun" @click="runRule(rule, true)">Dry Run</UButton>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section v-else aria-label="Automation job queue and execution history" class="space-y-4">
      <p v-if="tab === 'queue'" class="text-sm text-muted">
        Approved posts appear here when due. Check future posting times in
        <NuxtLink to="/editorial-planner" class="text-primary underline">Editorial Planner</NuxtLink>
        or <NuxtLink to="/blog-generation" class="text-primary underline">Blog Generation</NuxtLink>.
      </p>
      <form class="space-y-3 rounded-lg border border-default bg-default p-4" @submit.prevent="applyFilters">
        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <label class="space-y-1 text-sm">
            <span class="text-xs font-medium text-muted">Automation type</span>
            <select v-model="filters.kind" class="w-full rounded-md border border-default bg-default px-2.5 py-1.5">
              <option value="">All types</option>
              <option v-for="[kind, label] in kinds" :key="kind" :value="kind">{{ label }}</option>
            </select>
          </label>
          <label class="space-y-1 text-sm">
            <span class="text-xs font-medium text-muted">Status</span>
            <select v-model="filters.status" class="w-full rounded-md border border-default bg-default px-2.5 py-1.5">
              <option value="">All statuses</option>
              <option v-for="status in statuses" :key="status" :value="status">{{ automationStatuses[status].label }}</option>
            </select>
          </label>
          <label class="space-y-1 text-sm">
            <span class="text-xs font-medium text-muted">From date</span>
            <UInput v-model="filters.from" type="date" class="w-full" />
          </label>
          <label class="space-y-1 text-sm">
            <span class="text-xs font-medium text-muted">To date</span>
            <UInput v-model="filters.to" type="date" :min="filters.from || undefined" class="w-full" />
          </label>
          <label class="space-y-1 text-sm">
            <span class="text-xs font-medium text-muted">Search jobs</span>
            <UInput v-model="filters.search" type="search" maxlength="100" placeholder="Website, task, job #, or error" class="w-full" />
          </label>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <UButton type="submit" color="primary" size="sm">Apply filters</UButton>
          <UButton type="button" color="neutral" variant="ghost" size="sm" @click="clearFilters">Clear filters</UButton>
          <span class="ml-auto text-xs text-muted">Dates in {{ timezone }}</span>
        </div>
        <p v-if="filterError" role="alert" class="text-sm text-error">{{ filterError }}</p>
      </form>

      <AppErrorState
        v-if="jobsError"
        title="Job history unavailable"
        :message="jobsError"
        retryable
        @retry="loadJobs"
      />
      <USkeleton v-else-if="loadingJobs && !jobs.length" class="h-48 rounded-lg" />
      <AppEmptyState
        v-else-if="!jobs.length"
        title="No jobs found"
        description="Jobs from scheduled work and manual automation runs appear here."
      />
      <div v-else class="space-y-3">
        <div class="overflow-x-auto rounded-lg border border-default bg-default">
          <table class="w-full text-left text-sm">
            <thead class="bg-elevated text-xs text-muted">
              <tr>
                <th v-if="tab === 'queue'" scope="col" class="px-4 py-3">Position</th>
                <th scope="col" class="px-4 py-3">Task and website</th>
                <th scope="col" class="px-4 py-3">Status</th>
                <th scope="col" class="px-4 py-3">Scheduled</th>
                <th scope="col" class="px-4 py-3">Started</th>
                <th scope="col" class="px-4 py-3">Completed</th>
                <th scope="col" class="px-4 py-3">Result</th>
                <th scope="col" class="px-4 py-3"><span class="sr-only">Details</span></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="job in jobs" :key="job.id" class="border-t border-default">
                <td v-if="tab === 'queue'" class="px-4 py-3 tabular-nums">{{ job.position }}</td>
                <th scope="row" class="min-w-44 px-4 py-3 font-medium">
                  {{ automationLabels[job.kind] ?? job.kind }}
                  <span class="mt-1 block text-xs font-normal text-muted">{{ automationTarget(job) }} · #{{ job.id }}</span>
                </th>
                <td class="whitespace-nowrap px-4 py-3">
                  <UBadge :color="automationStatuses[job.status].color" variant="soft" size="sm">
                    {{ job.status === 'pending' && job.error_code === 'OPERATOR_PAUSE' ? 'Paused' : automationStatuses[job.status].label }}
                  </UBadge>
                  <span v-if="job.dry_run" class="mt-1 block text-xs text-muted">Dry run</span>
                  <span class="mt-1 block text-xs text-muted">{{ job.progress }}%</span>
                </td>
                <td class="min-w-36 px-4 py-3">{{ displayDate(job.scheduled_at) }}</td>
                <td class="min-w-32 px-4 py-3">{{ displayDate(job.started_at) }}</td>
                <td class="min-w-32 px-4 py-3">{{ displayDate(job.finished_at) }}</td>
                <td class="min-w-44 px-4 py-3 text-xs text-muted">{{ job.error || summarizeResult(job.result) || job.dependency_reason || '—' }}</td>
                <td class="px-4 py-3 text-right">
                  <UButton size="xs" color="neutral" variant="outline" :aria-label="`View job ${job.id} details`" @click="openJob(job)">Details</UButton>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="flex flex-wrap items-center justify-between gap-3">
          <p class="text-sm text-muted">{{ totalJobs.toLocaleString() }} jobs</p>
          <UPagination v-if="totalJobs > pageSize" v-model:page="page" :total="totalJobs" :items-per-page="pageSize" size="sm" />
        </div>
      </div>
    </section>

    <AutomationScheduleDialog
      v-model:open="scheduleOpen"
      :rule="selectedRule"
      :saving="command === 'schedule'"
      :error="scheduleError"
      @save="saveSchedule"
    />
    <AutomationJobDialog
      v-model:open="jobOpen"
      :job="selectedJob"
      :website="selectedJob ? automationTarget(selectedJob) : ''"
      :timezone="timezone"
      :busy="command === 'job'"
      :error="jobError"
      @action="changeJob"
    />
  </div>
</template>
