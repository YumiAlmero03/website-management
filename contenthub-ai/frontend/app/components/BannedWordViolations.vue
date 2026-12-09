<script setup lang="ts">
import type { BannedWordViolation } from '~/types/api'

defineProps<{ violations?: BannedWordViolation[] | null }>()
</script>

<template>
  <aside
    v-if="violations?.length"
    class="space-y-2 rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-100"
    aria-live="polite"
  >
    <p class="font-medium">Banned words and phrases</p>
    <ul class="space-y-1">
      <li v-for="violation in violations" :key="`${violation.section}:${violation.phrase}`" class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <mark class="rounded bg-amber-200 px-1 font-medium text-amber-950 dark:bg-amber-800 dark:text-white">{{ violation.phrase }}</mark>
        <span>{{ violation.section }} · {{ violation.count }} {{ violation.count === 1 ? 'occurrence' : 'occurrences' }}</span>
      </li>
    </ul>
  </aside>
</template>
