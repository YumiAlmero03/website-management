<script setup lang="ts">
import type { AutomationJob, AutomationJobAction } from '~/types/automation'
import {
  automationLabels,
  automationStatuses,
  intendedActions,
  jobDuration,
  operationCount,
  summarizeResult,
  visibleJobActions,
} from '~/utils/automation'
import { readDailyActivity } from '~/utils/dailyActivity'
import { formatDateTime } from '~/utils/format'

const props = defineProps<{
  job: AutomationJob | null
  website: string
  timezone: string
  busy: boolean
  error: string
}>()

const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ action: [action: AutomationJobAction] }>()

const pendingCancel = ref(false)
const savedActivity = computed(() => props.job?.kind === 'daily_report'
  ? readDailyActivity(props.job.result?.activity)
  : null)
const labels: Record<AutomationJobAction, string> = {
  pause: 'Pause',
  resume: 'Resume',
  cancel: 'Cancel job',
  retry: 'Retry job',
}

const operations = [
  { label: 'Records processed', keys: ['records_processed', 'processed'] },
  { label: 'Successful', keys: ['successful', 'succeeded'] },
  { label: 'Skipped', keys: ['skipped'] },
  { label: 'Failed', keys: ['failed'] },
  { label: 'API calls', keys: ['api_calls'] },
]

watch(() => [open.value, props.job?.id], () => { pendingCancel.value = false })

function date(value: string | null) {
  return value ? formatDateTime(value, props.timezone) : '—'
}

function requestAction(action: AutomationJobAction) {
  if (action === 'cancel') {
    pendingCancel.value = true
  }
  else {
    emit('action', action)
  }
}
</script>

<template>
  <UModal
    v-model:open="open"
    :title="job ? `${automationLabels[job.kind]} · Job #${job.id}` : 'Job details'"
    :description="website"
    :dismissible="!busy"
  >
    <template #body>
      <div v-if="job" class="space-y-5">
        <div class="flex flex-wrap items-center gap-2">
          <UBadge :color="automationStatuses[job.status].color" variant="soft">
            {{ job.status === 'pending' && job.error_code === 'OPERATOR_PAUSE' ? 'Paused' : automationStatuses[job.status].label }}
          </UBadge>
          <UBadge v-if="job.dry_run" color="info" variant="outline">Dry run</UBadge>
          <span class="text-sm text-muted">{{ job.progress }}% complete</span>
        </div>

        <dl class="grid grid-cols-2 gap-3 text-sm">
          <div><dt class="text-muted">Scheduled</dt><dd>{{ date(job.scheduled_at) }}</dd></div>
          <div><dt class="text-muted">Started</dt><dd>{{ date(job.started_at) }}</dd></div>
          <div><dt class="text-muted">Finished</dt><dd>{{ date(job.finished_at) }}</dd></div>
          <div><dt class="text-muted">Duration</dt><dd>{{ jobDuration(job) }}</dd></div>
          <div><dt class="text-muted">Attempts</dt><dd>{{ job.attempt_count }} / {{ job.max_attempts }}</dd></div>
          <div><dt class="text-muted">Retries</dt><dd>{{ Math.max(0, job.attempt_count - 1) }}</dd></div>
        </dl>

        <div v-if="job.worker_id || job.heartbeat_at" class="rounded-md border border-default p-3 text-sm">
          <dl class="grid grid-cols-2 gap-3">
            <div><dt class="text-muted">Worker</dt><dd class="break-all">{{ job.worker_id ?? '—' }}</dd></div>
            <div><dt class="text-muted">Heartbeat</dt><dd>{{ date(job.heartbeat_at) }}</dd></div>
            <div v-if="job.lease_expires_at"><dt class="text-muted">Lease expires</dt><dd>{{ date(job.lease_expires_at) }}</dd></div>
          </dl>
        </div>

        <UAlert
          v-if="job.error || job.dependency_reason"
          :color="job.status === 'failed' ? 'error' : 'warning'"
          variant="soft"
          :title="job.status === 'needs_verification' ? 'Verify the external result before retrying' : undefined"
          :description="job.error || job.dependency_reason || undefined"
        />

        <section v-if="job.result" aria-label="Job result" class="space-y-3">
          <h3 class="text-sm font-semibold">Result</h3>
          <p v-if="summarizeResult(job.result)" class="break-words text-sm">{{ summarizeResult(job.result) }}</p>
          <dl class="grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
            <div v-for="operation in operations" :key="operation.label">
              <dt class="text-muted">{{ operation.label }}</dt>
              <dd class="tabular-nums">{{ operationCount(job.result, operation.keys) ?? '—' }}</dd>
            </div>
          </dl>
          <div v-if="intendedActions(job.result).length" class="space-y-2">
            <h4 class="text-sm font-medium">Intended actions</h4>
            <ul class="list-disc space-y-1 pl-5 text-sm">
              <li v-for="(action, index) in intendedActions(job.result)" :key="index">{{ action }}</li>
            </ul>
          </div>
        </section>

        <DashboardDailyActivity
          v-if="savedActivity"
          :activity="savedActivity"
          :loading="false"
          error=""
          compact
        />

        <UAlert v-if="error" color="error" variant="soft" :description="error" />

        <div v-if="pendingCancel" class="flex flex-wrap items-center justify-between gap-3 rounded-md border border-default p-3">
          <p class="text-sm">Cancel this job?</p>
          <div class="flex gap-2">
            <UButton color="neutral" variant="outline" size="sm" :disabled="busy" @click="pendingCancel = false">Go back</UButton>
            <UButton
              color="error"
              size="sm"
              :loading="busy"
              @click="pendingCancel = false; emit('action', 'cancel')"
            >
              Confirm cancellation
            </UButton>
          </div>
        </div>
        <div v-else-if="visibleJobActions(job).length" class="flex flex-wrap justify-end gap-2">
          <UButton
            v-for="action in visibleJobActions(job)"
            :key="action"
            :color="action === 'cancel' ? 'error' : 'primary'"
            variant="outline"
            size="sm"
            :disabled="busy"
            @click="requestAction(action)"
          >
            {{ labels[action] }}
          </UButton>
        </div>
      </div>
    </template>
  </UModal>
</template>
