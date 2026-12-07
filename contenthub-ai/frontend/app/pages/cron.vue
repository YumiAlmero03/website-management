<script setup lang="ts">
import { extractErrorMessage, formatDateTime } from '~/utils/format'

interface CronRun {
  started_at: string
  finished_at: string | null
  status: string
  detail: string
}

interface CronTask {
  id: string
  label: string
  interval_minutes: number
  status: string
  last_triggered_at: string | null
  runs: CronRun[]
}

interface CronStatus {
  checked_at: string
  timezone: string
  indexing_time: string
  scheduler_status: string
  scheduler_last_checked_at: string | null
  google_submission_scheduler_status: string
  google_submission_scheduler_last_checked_at: string | null
  google_submission_poll_seconds: number
  tasks: CronTask[]
}

const { request } = useApiClient()
const status = ref<CronStatus>()
const pending = ref(false)
const error = ref('')
const selected = ref('scans')
const selectedTask = computed(() => status.value?.tasks.find(task => task.id === selected.value))

const labels: Record<string, string> = {
  active: 'Active',
  inactive: 'Inactive',
  disabled: 'Disabled',
  succeeded: 'Healthy',
  running: 'Running',
  failed: 'Needs attention',
  deferred: 'Deferred',
  skipped: 'Skipped',
  overdue: 'Overdue',
  unobserved: 'No runs recorded',
  unavailable: 'History unavailable',
}

function color(state: string) {
  if (['active', 'succeeded'].includes(state)) return 'success'
  if (['inactive', 'failed', 'overdue', 'unavailable'].includes(state)) return 'error'
  if (state === 'deferred') return 'warning'
  if (state === 'running') return 'info'
  return 'neutral'
}

function date(value: string | null) {
  return value ? formatDateTime(value, status.value?.timezone) : '—'
}

async function refresh() {
  if (pending.value) return
  pending.value = true
  error.value = ''
  try {
    status.value = await request<CronStatus>('/api/v1/cron')
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Failed to load cron status.')
  }
  finally {
    pending.value = false
  }
}

let refreshTimer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  void refresh()
  refreshTimer = setInterval(() => void refresh(), 30_000)
})
onUnmounted(() => clearInterval(refreshTimer))
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold">Cron &amp; Scheduler</h1>
        <p v-if="status" class="mt-1 text-xs text-muted">
          Last refreshed {{ date(status.checked_at) }} · {{ status.timezone }}
        </p>
      </div>
      <UButton color="neutral" variant="outline" size="sm" :loading="pending" @click="refresh">
        Refresh
      </UButton>
    </div>

    <AppErrorState v-if="error" title="Unable to refresh cron status" :message="error" retryable @retry="refresh" />

    <p v-if="pending && !status" role="status" class="text-sm text-muted">Loading cron status…</p>

    <template v-if="status">
      <div class="grid gap-4 md:grid-cols-2">
        <UCard>
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 class="text-sm font-semibold">Per-website Google submission scheduler</h2>
              <p class="mt-1 text-xs text-muted">
                Checks website daily schedules every {{ status.google_submission_poll_seconds }}s · Last check {{ date(status.google_submission_scheduler_last_checked_at) }}
              </p>
            </div>
            <UBadge :color="color(status.google_submission_scheduler_status)" variant="soft">
              {{ labels[status.google_submission_scheduler_status] || status.google_submission_scheduler_status }}
            </UBadge>
          </div>
        </UCard>

        <UCard>
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 class="text-sm font-semibold">Built-in indexing scheduler</h2>
              <p class="mt-1 text-xs text-muted">
                Runs daily at {{ status.indexing_time }} · Last check {{ date(status.scheduler_last_checked_at) }}
              </p>
            </div>
            <UBadge :color="color(status.scheduler_status)" variant="soft">
              {{ labels[status.scheduler_status] }}
            </UBadge>
          </div>
        </UCard>
      </div>

      <section aria-label="Scheduled tasks" class="space-y-3">
        <p class="text-xs text-muted">
          aaPanel task health is inferred from runs recorded by ContentHub. Intervals reflect the deployment defaults.
        </p>
        <div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          <button
            v-for="task in status.tasks"
            :key="task.id"
            type="button"
            :aria-pressed="selected === task.id"
            class="rounded-lg border border-default p-3 text-left hover:bg-elevated focus-visible:outline-2 focus-visible:outline-primary"
            :class="{ 'bg-elevated ring-1 ring-primary': selected === task.id }"
            @click="selected = task.id"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="text-sm font-semibold">{{ task.label }}</span>
              <UBadge :color="color(task.status)" variant="soft">{{ labels[task.status] }}</UBadge>
            </div>
            <p class="mt-2 text-xs text-muted">
              {{ task.interval_minutes === 1440 ? 'Daily' : `Every ${task.interval_minutes} min` }}
              · Last triggered {{ date(task.last_triggered_at) }}
            </p>
          </button>
        </div>
      </section>

      <UCard v-if="selectedTask">
        <template #header>
          <h2 class="text-sm font-semibold">{{ selectedTask.label }} run history</h2>
        </template>
        <div v-if="selectedTask.runs.length" class="overflow-x-auto">
          <table class="w-full text-left text-sm">
            <thead class="text-xs text-muted">
              <tr>
                <th scope="col" class="p-2">Started</th>
                <th scope="col" class="p-2">Finished</th>
                <th scope="col" class="p-2">Status</th>
                <th scope="col" class="p-2">Details</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="run in selectedTask.runs" :key="run.started_at" class="border-t border-default">
                <td class="whitespace-nowrap p-2">{{ date(run.started_at) }}</td>
                <td class="whitespace-nowrap p-2">{{ date(run.finished_at) }}</td>
                <td class="whitespace-nowrap p-2">
                  <UBadge :color="color(run.status)" variant="soft">{{ run.status === 'succeeded' ? 'Succeeded' : labels[run.status] }}</UBadge>
                </td>
                <td class="min-w-44 p-2">{{ run.detail }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="text-sm text-muted">
          {{ selectedTask.status === 'unavailable' ? 'Check permissions on the application’s cron history directory.' : 'History will appear when this task next runs.' }}
        </p>
      </UCard>
    </template>
  </div>
</template>
