<script setup lang="ts">
import type { DailyActivity } from '~/types/automation'
import { dailyActivityGroups } from '~/utils/dailyActivity'

defineProps<{
  activity: DailyActivity | null
  loading: boolean
  error: string
  compact?: boolean
}>()
const emit = defineEmits<{ retry: [] }>()
const headingId = useId()

const countFormatter = new Intl.NumberFormat('en-PH')
const dateFormatter = new Intl.DateTimeFormat('en-PH', { dateStyle: 'long', timeZone: 'UTC' })

function displayDay(value: string) {
  const date = new Date(`${value}T00:00:00Z`)
  return Number.isNaN(date.getTime()) ? value : dateFormatter.format(date)
}
</script>

<template>
  <section :aria-labelledby="headingId" class="space-y-3">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 :id="headingId" class="text-sm font-semibold">{{ compact ? 'Saved daily activity' : 'Daily Activity' }}</h2>
        <p v-if="activity" class="mt-0.5 text-xs text-muted">{{ displayDay(activity.date) }} · {{ activity.timezone }}</p>
      </div>
      <UButton v-if="!compact" to="/automation" color="neutral" variant="outline" size="xs">View automation</UButton>
    </div>
    <AppErrorState
      v-if="error"
      title="Daily activity unavailable"
      :message="error"
      retryable
      @retry="emit('retry')"
    />
    <div v-else-if="loading" class="grid gap-3 sm:grid-cols-2 xl:grid-cols-5" aria-label="Loading daily activity">
      <USkeleton v-for="group in dailyActivityGroups" :key="group.name" class="h-38 rounded-lg" />
    </div>
    <div
      v-else-if="activity"
      class="grid gap-3 sm:grid-cols-2"
      :class="{ 'lg:grid-cols-3 2xl:grid-cols-5': !compact }"
    >
      <div v-for="group in dailyActivityGroups" :key="group.name" class="rounded-lg border border-default bg-default p-3.5">
        <h3 class="mb-2 text-sm font-medium">{{ group.name }}</h3>
        <dl class="space-y-1.5">
          <div v-for="metric in group.metrics" :key="metric.key" class="flex justify-between gap-3 text-xs">
            <dt class="text-muted">{{ metric.label }}</dt>
            <dd class="text-right font-semibold tabular-nums">{{ countFormatter.format(activity[metric.key]) }}</dd>
          </div>
        </dl>
      </div>
    </div>
  </section>
</template>
