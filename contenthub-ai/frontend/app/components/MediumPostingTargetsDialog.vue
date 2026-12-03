<script setup lang="ts">
import type { Medium, MediumLimits, MediumPostingTargets } from '~/types/mediums'
import { formatPostingLimit, mediumPostTypes, parsePostingLimit } from '~/utils/mediums'
import { extractErrorMessage } from '~/utils/format'

const props = defineProps<{
  medium: Medium | null
  websites: { id: number; name: string }[]
}>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ updated: [medium: Medium] }>()
const api = useMediumsApi()
const targets = ref<MediumPostingTargets | null>(null)
const websiteId = ref<number | null>(null)
const day = ref('')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
let version = 0

const fields = [
  { key: 'backlink_posts_per_day', label: 'Backlink posts per day' },
  { key: 'backlink_posts_per_month', label: 'Backlink posts per month' },
  { key: 'random_posts_per_day', label: 'Random posts per day' },
  { key: 'random_posts_per_month', label: 'Random posts per month' },
] as const
const allocationInput = ref<Record<keyof MediumLimits, string>>({
  backlink_posts_per_day: '',
  backlink_posts_per_month: '',
  random_posts_per_day: '',
  random_posts_per_month: '',
})
const siteOptions = computed(() => props.websites.filter(site => props.medium?.assigned_website_ids.includes(site.id)))

async function load() {
  const medium = props.medium
  if (!open.value || !medium) return
  const requestVersion = ++version
  loading.value = true
  error.value = ''
  try {
    const result = await api.targets(medium.id, day.value || undefined, websiteId.value ?? undefined)
    if (requestVersion === version) targets.value = result
  }
  catch (err) {
    if (requestVersion === version) error.value = extractErrorMessage(err, 'Could not load posting counts.')
  }
  finally {
    if (requestVersion === version) loading.value = false
  }
}

watch(() => [open.value, props.medium?.id] as const, ([visible]) => {
  version++
  if (!visible) return
  targets.value = null
  websiteId.value = null
  day.value = ''
  void load()
})

watch(() => [props.medium, websiteId.value] as const, ([medium, id]) => {
  const allocation = medium?.website_allocations?.find(site => site.website_id === id)
  for (const { key } of fields) allocationInput.value[key] = String(allocation?.[key] ?? '')
})

async function saveAllocation() {
  if (!props.medium || websiteId.value === null) return
  saving.value = true
  error.value = ''
  try {
    const input = allocationInput.value
    const medium = await api.saveAllocation(props.medium.id, websiteId.value, {
      backlink_posts_per_day: parsePostingLimit(input.backlink_posts_per_day),
      backlink_posts_per_month: parsePostingLimit(input.backlink_posts_per_month),
      random_posts_per_day: parsePostingLimit(input.random_posts_per_day),
      random_posts_per_month: parsePostingLimit(input.random_posts_per_month),
    })
    emit('updated', medium)
    await load()
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not save website allocation.')
  }
  finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" :title="medium ? `Posting targets · ${medium.account_name}` : 'Posting targets'" :ui="{ content: 'sm:max-w-3xl' }">
    <template #body>
      <div class="space-y-4">
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="space-y-1 text-sm">
            <span>Scope</span>
            <select v-model="websiteId" class="w-full rounded-md border border-default bg-default px-3 py-2" @change="load">
              <option :value="null">All assigned websites</option>
              <option v-for="site in siteOptions" :key="site.id" :value="site.id">{{ site.name }}</option>
            </select>
          </label>
          <label class="space-y-1 text-sm">
            <span>Date in Asia/Manila</span>
            <UInput v-model="day" type="date" class="w-full" @change="load" />
          </label>
        </div>
        <UAlert v-if="error" color="error" variant="soft" :description="error" />
        <USkeleton v-if="loading" class="h-40 w-full" />
        <div v-else-if="targets" class="overflow-x-auto">
          <p class="mb-2 text-xs text-muted">{{ targets.date }} · {{ targets.timezone }}</p>
          <table class="w-full text-left text-xs">
            <thead class="text-muted">
              <tr>
                <th v-for="label in ['Post type', 'Period', 'Limit', 'Planned', 'Reserved', 'Published', 'Failed', 'Cancelled', 'Remaining']" :key="label" scope="col" class="px-1.5 py-2">{{ label }}</th>
              </tr>
            </thead>
            <tbody v-for="(label, kind) in mediumPostTypes" :key="kind">
              <tr v-for="period in ['daily', 'monthly'] as const" :key="period" class="border-t border-default">
                <th scope="row" class="px-1.5 py-2 font-medium">{{ label }}</th>
                <td class="px-1.5 py-2 capitalize">{{ period }}</td>
                <td class="px-1.5 py-2">{{ formatPostingLimit(targets[kind][period].limit) }}</td>
                <td class="px-1.5 py-2">{{ targets[kind][period].planned }}</td>
                <td class="px-1.5 py-2">{{ targets[kind][period].reserved }}</td>
                <td class="px-1.5 py-2">{{ targets[kind][period].published }}</td>
                <td class="px-1.5 py-2">{{ targets[kind][period].failed }}</td>
                <td class="px-1.5 py-2">{{ targets[kind][period].cancelled }}</td>
                <td class="px-1.5 py-2 font-semibold">{{ targets[kind][period].remaining ?? 'Unlimited' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <form v-if="websiteId !== null && !medium?.is_archived" class="space-y-3 rounded-md border border-default p-3" @submit.prevent="saveAllocation">
          <div>
            <h3 class="text-sm font-medium">Website allocation</h3>
            <p class="text-xs text-muted">Website caps apply alongside the shared account limits.</p>
          </div>
          <div class="grid gap-3 sm:grid-cols-2">
            <label v-for="field in fields" :key="field.key" class="space-y-1 text-xs">
              <span>{{ field.label }}</span>
              <UInput v-model="allocationInput[field.key]" type="number" min="0" step="1" placeholder="Unset" class="w-full" />
            </label>
          </div>
          <UButton type="submit" size="sm" :loading="saving">Save allocation</UButton>
        </form>
      </div>
    </template>
  </UModal>
</template>
