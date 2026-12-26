<script setup lang="ts">
import { Search, Settings2 } from 'lucide-vue-next'
import type { AiFunction, AiProviderItem } from '~/types/api'
import { functionChanges, groupFunctions, providerName, type FunctionChoices } from '~/utils/aiFunctions'
import { extractErrorMessage } from '~/utils/format'

const props = defineProps<{ active: boolean, providers: AiProviderItem[] }>()
defineEmits<{ configure: [] }>()
const { request } = useApiClient()
const toast = useToast()

const rows = ref<AiFunction[]>([])
const choices = ref<FunctionChoices>({})
const search = ref('')
const loading = ref(false)
const saving = ref(false)
const loadError = ref('')
const saveError = ref('')
const groups = computed(() => groupFunctions(rows.value, search.value))
const changes = computed(() => functionChanges(rows.value, choices.value))
const count = computed(() => Object.keys(changes.value).length)
const unavailable = computed(() => rows.value.filter(row => {
  const id = choices.value[row.key]
  return id != null && !row.options.some(option => option.provider_id === id)
}))
const invalidChange = computed(() => unavailable.value.some(row => row.key in changes.value))

function reset() {
  choices.value = Object.fromEntries(rows.value.map(row => [row.key, row.provider_id]))
  saveError.value = ''
}

async function load() {
  if (loading.value || saving.value) return
  loading.value = true
  loadError.value = ''
  try {
    const result = await request<AiFunction[]>('/api/v1/ai/functions')
    const edits = changes.value
    rows.value = result
    reset()
    Object.assign(choices.value, edits)
  }
  catch (error) {
    loadError.value = extractErrorMessage(error, 'Could not load the AI functions.')
  }
  finally {
    loading.value = false
  }
}

async function save() {
  if (!count.value || saving.value || invalidChange.value) return
  saving.value = true
  saveError.value = ''
  try {
    rows.value = await request<AiFunction[]>('/api/v1/ai/functions', {
      method: 'PATCH',
      body: { assignments: changes.value },
    })
    reset()
    toast.add({ title: 'AI function settings saved', color: 'success' })
  }
  catch (error) {
    saveError.value = extractErrorMessage(error, 'Could not save the assignments. Try again.')
  }
  finally {
    saving.value = false
  }
}

// Keep unsaved choices when switching tabs to add or edit a configuration.
watch(() => props.active, (active) => {
  if (active) void load()
}, { immediate: true })
</script>

<template>
  <section class="space-y-4 text-xs" aria-labelledby="ai-functions-title">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 id="ai-functions-title" class="text-base font-semibold text-slate-900 dark:text-slate-100">
          AI functions <span v-if="rows.length" class="ml-1 text-sm font-normal text-slate-500">({{ rows.length }})</span>
        </h2>
        <p class="mt-1 text-slate-600 dark:text-slate-400">
          Choices apply across all websites. Automatic keeps each function’s usual provider rules.
        </p>
      </div>
      <UButton size="xs" variant="outline" color="neutral" @click="$emit('configure')">
        <Settings2 class="size-3.5" /> Manage configurations
      </UButton>
    </div>

    <AppErrorState v-if="loadError" title="AI functions unavailable" :message="loadError" retryable @retry="load" />
    <USkeleton v-else-if="loading && !rows.length" class="h-60 w-full" />
    <template v-else-if="rows.length">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <label class="relative w-full sm:w-72">
          <Search class="pointer-events-none absolute top-2.5 left-3 size-4 text-slate-400" aria-hidden="true" />
          <input
            v-model="search" type="search" placeholder="Search functions" aria-label="Search functions"
            class="h-9 w-full rounded-md border border-slate-200 bg-white pr-3 pl-9 focus:border-teal-600 focus:outline-teal-600 dark:border-slate-700 dark:bg-slate-900"
          >
        </label>
        <p class="text-slate-500 dark:text-slate-400">
          Each choice uses the model shown. Changing a configuration updates all functions that use it.
        </p>
      </div>

      <p v-if="!providers.length" class="rounded-lg bg-amber-50 p-3 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
        Use Add AI Config to set up a provider, then choose it below.
      </p>
      <p v-if="unavailable.length" role="alert" class="rounded-lg bg-amber-50 p-3 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
        Choose a replacement or Automatic for {{ unavailable.map(row => row.label).join(', ') }}.
      </p>
      <AppEmptyState v-if="!groups.length" title="No matching functions" description="Try another term or clear the search.">
        <template #actions>
          <UButton size="xs" variant="outline" @click="search = ''">Clear search</UButton>
        </template>
      </AppEmptyState>

      <section
        v-for="group in groups" :key="group.name"
        class="overflow-hidden rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900"
      >
        <h3 class="border-b border-slate-200 bg-slate-50 px-4 py-2.5 font-semibold text-slate-700 dark:border-slate-800 dark:bg-slate-800/70 dark:text-slate-200">
          {{ group.name }}
        </h3>
        <div class="divide-y divide-slate-100 dark:divide-slate-800">
          <div
            v-for="row in group.items" :key="row.key"
            class="grid items-center gap-2 px-4 py-3 sm:grid-cols-2 sm:gap-6"
            :class="{ 'bg-teal-50/50 dark:bg-teal-950/25': row.key in changes }"
          >
            <div>
              <label :for="'function-' + row.key" class="font-medium text-slate-900 dark:text-slate-100">
                {{ row.label }}
              </label>
              <span v-if="row.key in changes" class="ml-2 text-[11px] text-teal-700 dark:text-teal-300">Unsaved</span>
              <p :id="'help-' + row.key" class="mt-1 leading-relaxed text-slate-500 dark:text-slate-400">{{ row.description }}</p>
            </div>
            <div class="min-w-0">
              <select
                :id="'function-' + row.key" v-model="choices[row.key]" :aria-describedby="'help-' + row.key"
                :disabled="saving || loading || (!row.options.length && choices[row.key] == null)"
                class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs text-slate-900 focus:border-teal-600 focus:outline-teal-600 disabled:opacity-70 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
              >
                <option :value="null">Automatic · {{ row.automatic }}</option>
                <option v-if="unavailable.includes(row)" :value="choices[row.key]" disabled>
                  Unavailable · {{ providers.find(p => p.id === choices[row.key])?.name || ('Configuration #' + choices[row.key]) }}
                </option>
                <option v-for="option in row.options" :key="option.provider_id" :value="option.provider_id">
                  {{ option.name }} · {{ providerName(option.provider_type) }} · {{ option.model }}
                </option>
              </select>
              <p v-if="!row.options.length" class="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
                Add or enable {{ row.provider_types.map(providerName).join(' or ') }} to choose a configuration.
              </p>
            </div>
          </div>
        </div>
      </section>
      <div class="sticky bottom-3 z-10 rounded-lg border border-slate-200 bg-white p-3 shadow-sm dark:border-slate-700 dark:bg-slate-900">
        <p v-if="saveError" role="alert" class="mb-2 text-red-600 dark:text-red-400">{{ saveError }}</p>
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span aria-live="polite" class="text-slate-600 dark:text-slate-300">
            {{ count ? count + ' unsaved ' + (count === 1 ? 'change' : 'changes') : 'All changes saved' }}
          </span>
          <div class="flex items-center gap-2">
            <UButton size="sm" variant="ghost" color="neutral" :disabled="!count || saving || loading" @click="reset">Discard</UButton>
            <UButton size="sm" :loading="saving" :disabled="!count || loading || invalidChange" @click="save">Save changes</UButton>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>
