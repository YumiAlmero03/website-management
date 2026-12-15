<script setup lang="ts">
import type { ContentSource } from '~/types/contentSources'
import type { AutomationJob } from '~/types/automation'
import { automationStatuses } from '~/utils/automation'
import { formatDateTime, humanizeCategory } from '~/utils/format'

const props = defineProps<{ source: ContentSource; job?: AutomationJob }>()
const counts = computed(() => props.source.last_refresh_counts)
const warning = computed(() => !['ok', 'not_modified', 'not_checked', 'checking'].includes(props.source.retrieval_status))
</script>

<template>
  <section aria-label="Refresh details" aria-live="polite" class="space-y-2 rounded-md border border-default p-2.5 text-xs">
    <dl class="space-y-1">
      <div class="flex justify-between gap-2">
        <dt class="text-muted">Retrieval</dt>
        <dd v-if="job" class="font-medium text-primary">Job #{{ job.id }} · {{ automationStatuses[job.status].label }}</dd>
        <dd v-else :class="warning ? 'text-warning' : 'font-medium'">{{ humanizeCategory(source.retrieval_status) }}</dd>
      </div>
      <div class="flex justify-between gap-2"><dt class="text-muted">Last checked</dt><dd>{{ formatDateTime(source.last_checked_at) }}</dd></div>
      <div class="flex justify-between gap-2"><dt class="text-muted">Last success</dt><dd>{{ formatDateTime(source.last_success_at) }}</dd></div>
      <div v-if="source.retry_after_at" class="flex justify-between gap-2"><dt class="text-muted">Retry after</dt><dd>{{ formatDateTime(source.retry_after_at) }}</dd></div>
    </dl>
    <p v-if="job?.error || job?.dependency_reason" class="break-words text-warning">{{ job.error || job.dependency_reason }}</p>
    <p v-else-if="!job && source.retrieval_message" class="break-words" :class="warning ? 'text-warning' : 'text-muted'">{{ source.retrieval_message }}</p>
    <dl v-if="counts" aria-label="Last refresh counts" class="flex flex-wrap justify-between gap-2 border-t border-default pt-2 text-xs tabular-nums">
      <div><dt class="text-muted">Retrieved</dt><dd class="font-medium">{{ counts.retrieved }}</dd></div>
      <div><dt class="text-muted">Newly added</dt><dd class="font-medium">{{ counts.added }}</dd></div>
      <div><dt class="text-muted">Updated</dt><dd class="font-medium">{{ counts.updated }}</dd></div>
      <div><dt class="text-muted">Skipped</dt><dd class="font-medium">{{ counts.skipped }}</dd></div>
      <div><dt class="text-muted">Invalid</dt><dd class="font-medium" :class="{ 'text-error': counts.invalid }">{{ counts.invalid }}</dd></div>
    </dl>
  </section>
</template>
