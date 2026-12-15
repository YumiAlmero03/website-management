<script setup lang="ts">
import type {
  BacklinkIndexingItem,
  MediumBacklinkAvailabilityResponse,
} from '~/types/api'
import {
  buildManualBacklinkSubmission,
  formatWebsiteBacklinkOption,
  validateManualBacklinkInput,
} from '~/utils/backlinkIndexing'
import { extractErrorMessage } from '~/utils/format'

export interface BacklinkWebsiteOption {
  id: number
  name: string
  status?: string
}

const props = withDefaults(
  defineProps<{
    open: boolean
    websites?: BacklinkWebsiteOption[]
    defaultWebsiteId?: number | null
    fallbackWebsite?: BacklinkWebsiteOption | null
    medium?: { id: number; account_name: string } | null
    editingBacklink?: BacklinkIndexingItem | null
  }>(),
  {
    websites: undefined,
    defaultWebsiteId: null,
    fallbackWebsite: null,
    medium: null,
    editingBacklink: null,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: [item: BacklinkIndexingItem]
}>()

const { request } = useApiClient()
const uiStore = useUiStore()
const toast = useToast()

const selectedWebsiteId = ref<number | null>(null)
const url = ref('')
const saving = ref(false)
const loadingAvailability = ref(false)
const unavailableWebsiteIds = ref<Set<number>>(new Set())
const formError = ref('')
let availabilityRequestId = 0

const isEditMode = computed(() => Boolean(props.editingBacklink))
const modalTitle = computed(() => (isEditMode.value ? 'Edit Backlink URL' : 'Add Backlink'))

const isOpen = computed({
  get: () => props.open,
  set: (value: boolean) => emit('update:open', value),
})

const websiteOptions = computed<BacklinkWebsiteOption[]>(() => {
  const source = props.websites ?? uiStore.websitesCatalog
  const byId = new Map<number, BacklinkWebsiteOption>()
  const pinnedWebsiteId = props.editingBacklink?.root_website_id ?? props.defaultWebsiteId
  for (const site of source) {
    if (site.status === 'archived' && site.id !== pinnedWebsiteId) continue
    byId.set(site.id, { id: site.id, name: site.name, status: site.status })
  }
  if (props.fallbackWebsite && !byId.has(props.fallbackWebsite.id)) {
    byId.set(props.fallbackWebsite.id, props.fallbackWebsite)
  }
  if (props.editingBacklink && !byId.has(props.editingBacklink.root_website_id)) {
    byId.set(props.editingBacklink.root_website_id, {
      id: props.editingBacklink.root_website_id,
      name: props.editingBacklink.root_website_name,
    })
  }
  return Array.from(byId.values()).sort((a, b) => a.name.localeCompare(b.name))
})

function resetForm() {
  if (props.editingBacklink) {
    selectedWebsiteId.value = props.editingBacklink.root_website_id
    url.value = props.editingBacklink.referring_url
  }
  else {
    selectedWebsiteId.value = props.defaultWebsiteId ?? null
    url.value = ''
  }
  unavailableWebsiteIds.value = new Set()
  formError.value = ''
}

async function loadMediumAvailability() {
  if (!props.medium || isEditMode.value) {
    unavailableWebsiteIds.value = new Set()
    return
  }
  const currentReq = ++availabilityRequestId
  loadingAvailability.value = true
  try {
    const res = await request<MediumBacklinkAvailabilityResponse>(
      `/api/v1/mediums/${props.medium.id}/backlink-availability`,
    )
    if (currentReq !== availabilityRequestId) return
    const taken = new Set(res.registered_website_ids)
    unavailableWebsiteIds.value = taken
    if (selectedWebsiteId.value !== null && taken.has(selectedWebsiteId.value)) {
      selectedWebsiteId.value = null
    }
  }
  catch {
    if (currentReq === availabilityRequestId) {
      unavailableWebsiteIds.value = new Set()
    }
  }
  finally {
    if (currentReq === availabilityRequestId) {
      loadingAvailability.value = false
    }
  }
}

watch(
  () => [props.open, props.medium?.id ?? null, props.editingBacklink?.id ?? null] as const,
  async ([opened]) => {
    if (!opened) return
    resetForm()
    const tasks: Promise<unknown>[] = []
    if ((!props.websites || props.websites.length === 0) && !uiStore.filtersLoaded) {
      tasks.push(uiStore.refreshGlobalSelectors())
    }
    if (props.medium && !isEditMode.value) {
      tasks.push(loadMediumAvailability())
    }
    if (tasks.length) {
      await Promise.all(tasks)
      if (!isEditMode.value && selectedWebsiteId.value === null && props.defaultWebsiteId) {
        if (!unavailableWebsiteIds.value.has(props.defaultWebsiteId)) {
          selectedWebsiteId.value = props.defaultWebsiteId
        }
      }
    }
  },
  { immediate: true },
)

async function submit() {
  formError.value = ''
  const validationError = validateManualBacklinkInput({
    websiteId: selectedWebsiteId.value,
    url: url.value,
    unavailableWebsiteIds: isEditMode.value ? undefined : unavailableWebsiteIds.value,
  })
  if (validationError) {
    formError.value = validationError
    return
  }

  saving.value = true
  try {
    const submission = buildManualBacklinkSubmission({
      websiteId: selectedWebsiteId.value as number,
      url: url.value,
      mediumId: props.medium?.id ?? null,
      editingBacklinkId: props.editingBacklink?.id ?? null,
    })
    const saved = await request<BacklinkIndexingItem>(submission.endpoint, {
      method: submission.method,
      body: submission.body,
    })
    isOpen.value = false
    toast.add({
      title: isEditMode.value ? 'Backlink URL updated' : 'Backlink saved',
      description: isEditMode.value
        ? 'Verification and indexing statuses were reset for the updated URL.'
        : 'Added to Backlink Bank and queued for Backlink Indexing checks.',
      color: 'success',
    })
    emit('saved', saved)
  }
  catch (err) {
    const message = extractErrorMessage(
      err,
      isEditMode.value ? 'Could not update backlink URL.' : 'Could not save backlink.',
    )
    formError.value = message
    toast.add({
      title: isEditMode.value ? 'Could not update backlink URL' : 'Could not save backlink',
      description: message,
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal v-model:open="isOpen" :title="modalTitle">
    <template #body>
      <form class="space-y-3 text-xs" @submit.prevent="submit">
        <UAlert v-if="formError" color="error" variant="subtle" :description="formError" />

        <div>
          <label for="add-backlink-website" class="mb-1 block font-medium">Website *</label>
          <select
            id="add-backlink-website"
            v-model="selectedWebsiteId"
            required
            :disabled="isEditMode || loadingAvailability"
            class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs disabled:opacity-60 dark:border-slate-700 dark:bg-slate-950"
          >
            <option :value="null" disabled>
              {{ loadingAvailability ? 'Checking website availability…' : 'Select a registered website' }}
            </option>
            <option
              v-for="site in websiteOptions"
              :key="site.id"
              :value="site.id"
              :disabled="!isEditMode && unavailableWebsiteIds.has(site.id)"
            >
              {{ formatWebsiteBacklinkOption(site.name, !isEditMode && unavailableWebsiteIds.has(site.id)) }}
            </option>
          </select>
        </div>

        <div>
          <label for="add-backlink-url" class="mb-1 block font-medium">URL *</label>
          <UInput
            id="add-backlink-url"
            v-model="url"
            type="url"
            placeholder="https://example.com/published-backlink"
            required
            class="w-full"
          />
        </div>

        <div class="flex justify-end gap-2 pt-2">
          <UButton
            type="button"
            color="neutral"
            variant="outline"
            size="sm"
            :disabled="saving"
            @click="isOpen = false"
          >
            Cancel
          </UButton>
          <UButton type="submit" color="primary" size="sm" :loading="saving" :disabled="loadingAvailability">
            Save Backlink
          </UButton>
        </div>
      </form>
    </template>
  </UModal>
</template>
