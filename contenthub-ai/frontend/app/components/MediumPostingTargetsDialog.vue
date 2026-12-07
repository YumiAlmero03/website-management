<script setup lang="ts">
import type { Medium, MediumPostingTargets, MediumPostType } from '~/types/mediums'
import {
  buildPostingLimitsPayload,
  formatPostingLimit,
  mediumPostTypes,
  postingPeriodOptions,
  readPostingLimitSelection,
  type PostingLimitSelection,
} from '~/utils/mediums'
import { extractErrorMessage } from '~/utils/format'

const props = defineProps<{
  medium: Medium | null
  websites: { id: number; name: string; status?: string }[]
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

const postTypeRows: { key: MediumPostType; label: string }[] = [
  { key: 'backlink_post', label: `${mediumPostTypes.backlink_post}s` },
  { key: 'random_post', label: `${mediumPostTypes.random_post}s` },
]
const allocationInput = reactive<Record<MediumPostType, PostingLimitSelection>>({
  backlink_post: { day: '', week: '', month: '' },
  random_post: { day: '', week: '', month: '' },
})
const siteOptions = computed(() =>
  props.websites.filter(site => !site.status || site.status === 'active'),
)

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
  allocationInput.backlink_post = readPostingLimitSelection(allocation, 'backlink_post')
  allocationInput.random_post = readPostingLimitSelection(allocation, 'random_post')
})

async function saveAllocation() {
  if (!props.medium || websiteId.value === null) return
  saving.value = true
  error.value = ''
  try {
    const medium = await api.saveAllocation(
      props.medium.id,
      websiteId.value,
      buildPostingLimitsPayload(allocationInput.backlink_post, allocationInput.random_post),
    )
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
              <tr v-for="period in ['daily', 'weekly', 'monthly'] as const" :key="period" class="border-t border-default">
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
            <div v-for="field in postTypeRows" :key="field.key" class="space-y-1 text-xs">
              <span class="block font-medium">{{ field.label }}</span>
              <div class="grid grid-cols-3 gap-2">
                <label v-for="period in postingPeriodOptions" :key="period.value" class="space-y-1">
                  <span>{{ period.label }}</span>
                  <UInput v-model="allocationInput[field.key][period.value]" type="number" min="0" step="1"
                    placeholder="Unset" :aria-label="`${field.label} allocation per ${period.value}`" class="w-full" />
                </label>
              </div>
            </div>
          </div>
          <UButton type="submit" size="sm" :loading="saving">Save allocation</UButton>
        </form>
      </div>
    </template>
  </UModal>
</template>
