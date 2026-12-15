<script setup lang="ts">
import type { ManualPostingTask, Medium, MediumPostType } from '~/types/mediums'
import { localInputToUtcIso } from '~/utils/ai'
import { extractErrorMessage, formatDateTime, humanizeCategory } from '~/utils/format'
import { mediumPostTypes, publicHttpLink } from '~/utils/mediums'

const props = defineProps<{ medium?: Medium; websiteId?: number | null }>()
const emit = defineEmits<{ changed: [] }>()
const api = useMediumsApi()
const uiStore = useUiStore()
const toast = useToast()
const tasks = ref<ManualPostingTask[]>([])
const loading = ref(false)
const saving = ref(false)
const errorMessage = ref('')
const status = ref('')
const editing = ref(false)
const finishTarget = ref<ManualPostingTask | null>(null)
const cancelTask = ref(false)
const publishedUrl = ref('')
const form = reactive({
  websiteId: 0, postType: 'random_post' as MediumPostType, schedule: '', caption: '',
  targetUrl: '', media: '', instructions: '', requestKey: '',
})
const choices = computed(() => uiStore.websitesCatalog.filter(site => site.status === 'active'))
let loadVersion = 0

function websiteName(id: number) {
  return uiStore.websitesCatalog.find(site => site.id === id)?.name ?? `Website #${id}`
}

async function load() {
  const version = ++loadVersion
  loading.value = true
  errorMessage.value = ''
  try {
    const data = await api.manualTasks(
      { website_id: props.websiteId ?? undefined, status: status.value || undefined },
      props.medium?.id,
    )
    if (version === loadVersion) tasks.value = data.items
  }
  catch (error) {
    if (version === loadVersion) errorMessage.value = extractErrorMessage(error, 'Could not load manual tasks.')
  }
  finally {
    if (version === loadVersion) loading.value = false
  }
}

function startTask() {
  Object.assign(form, {
    websiteId: choices.value[0]?.id ?? 0,
    postType: 'random_post', schedule: '', caption: '', targetUrl: '', media: '', instructions: '',
    requestKey: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join(''),
  })
  editing.value = true
}

async function save() {
  if (!props.medium || !form.websiteId || saving.value) return
  const scheduledAt = localInputToUtcIso(form.schedule, 'Asia/Manila')
  if (!scheduledAt) {
    errorMessage.value = 'Choose a valid posting date and time.'
    return
  }
  saving.value = true
  errorMessage.value = ''
  try {
    await api.createManualTask(props.medium.id, {
      website_id: form.websiteId,
      post_type: form.postType,
      scheduled_at: scheduledAt,
      idempotency_key: form.requestKey,
      caption: form.caption.trim(),
      target_url: form.targetUrl.trim() || null,
      media_urls: form.media.split('\n').map(value => value.trim()).filter(Boolean),
      instructions: form.instructions.trim(),
    })
    editing.value = false
    toast.add({ title: 'Manual posting task created', color: 'success' })
    emit('changed')
    await load()
  }
  catch (error) {
    errorMessage.value = extractErrorMessage(error, 'Could not create the manual task.')
  }
  finally {
    saving.value = false
  }
}

function chooseFinish(task: ManualPostingTask, cancel: boolean) {
  finishTarget.value = task
  cancelTask.value = cancel
  publishedUrl.value = ''
  errorMessage.value = ''
}

async function finish() {
  const task = finishTarget.value
  if (!task || saving.value) return
  saving.value = true
  errorMessage.value = ''
  try {
    if (cancelTask.value) await api.cancelManualTask(task.id)
    else await api.completeManualTask(task.id, publishedUrl.value.trim() || null)
    toast.add({ title: cancelTask.value ? 'Manual task cancelled' : 'Manual task marked as completed', color: 'success' })
    finishTarget.value = null
    emit('changed')
    await load()
  }
  catch (error) {
    errorMessage.value = extractErrorMessage(error, 'Could not update the manual task.')
  }
  finally {
    saving.value = false
  }
}

async function copy(value: string, label: string) {
  try {
    await navigator.clipboard.writeText(value)
    toast.add({ title: `${label} copied`, color: 'success' })
  }
  catch {
    toast.add({ title: `Could not copy ${label.toLowerCase()}`, color: 'error' })
  }
}

watch([() => props.websiteId, () => props.medium?.id, status], () => {
  tasks.value = []
  finishTarget.value = null
  void load()
}, { immediate: true })
</script>

<template>
  <section class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <label class="flex items-center gap-2 text-sm">
        <span>Status</span>
        <USelect v-model="status" :items="[
          { label: 'All statuses', value: '' }, { label: 'Pending', value: 'pending' },
          { label: 'Completed', value: 'completed' }, { label: 'Cancelled', value: 'cancelled' },
        ]" />
      </label>
      <UButton v-if="medium?.is_active && !medium.is_archived && choices.length" size="sm" @click="startTask">
        Create manual task
      </UButton>
      <UButton v-if="!medium" to="/mediums?category=manual" size="sm" color="neutral" variant="outline">
        Manage Manual Mediums
      </UButton>
    </div>

    <UAlert v-if="errorMessage" color="error" :description="errorMessage" />

    <form v-if="editing" class="grid gap-3 rounded-lg border border-default p-4 sm:grid-cols-2" @submit.prevent="save">
      <label class="space-y-1 text-sm">
        <span>Website</span>
        <USelect v-model="form.websiteId" class="block" :items="choices.map(site => ({ label: site.name, value: site.id }))" />
      </label>
      <label class="space-y-1 text-sm">
        <span>Post type</span>
        <USelect v-model="form.postType" class="block" :items="Object.entries(mediumPostTypes).map(([value, label]) => ({ value, label }))" />
      </label>
      <label class="space-y-1 text-sm sm:col-span-2">
        <span>Scheduled time (Asia/Manila)</span>
        <UInput v-model="form.schedule" class="block" type="datetime-local" required />
      </label>
      <label class="space-y-1 text-sm sm:col-span-2">
        <span>Prepared content</span>
        <UTextarea v-model="form.caption" class="block" :rows="3" required />
      </label>
      <label class="space-y-1 text-sm sm:col-span-2">
        <span>{{ form.postType === 'backlink_post' ? 'Approved target URL' : 'Target URL' }}</span>
        <UInput v-model="form.targetUrl" type="url" class="block" :required="form.postType === 'backlink_post'" />
      </label>
      <label class="space-y-1 text-sm sm:col-span-2">
        <span>Media URLs (one per line)</span>
        <UTextarea v-model="form.media" class="block" :rows="2" />
      </label>
      <label class="space-y-1 text-sm sm:col-span-2">
        <span>Posting instructions</span>
        <UTextarea v-model="form.instructions" class="block" :rows="2" />
      </label>
      <div class="flex gap-2 sm:col-span-2">
        <UButton type="submit" :loading="saving">Save task</UButton>
        <UButton color="neutral" variant="outline" :disabled="saving" @click="editing = false">Close form</UButton>
      </div>
    </form>

    <p v-if="loading" role="status" class="text-sm text-muted">Loading manual tasks…</p>
    <p v-else-if="!tasks.length && !errorMessage" class="text-sm text-muted">No manual tasks match this view.</p>
    <article v-for="task in tasks" :key="task.id" class="space-y-3 rounded-lg border border-default p-4">
      <div class="flex flex-wrap justify-between gap-2">
        <div>
          <h3 class="font-medium">{{ task.account_name }} · {{ mediumPostTypes[task.post_type] }}</h3>
          <p class="text-sm text-muted">{{ task.post_type === 'random_post' ? 'Random' : websiteName(task.website_id) }} · {{ formatDateTime(task.scheduled_at) }} Asia/Manila</p>
        </div>
        <UBadge :color="task.status === 'completed' ? 'success' : 'neutral'" variant="subtle" class="self-start">{{ humanizeCategory(task.status) }}</UBadge>
      </div>
      <p class="whitespace-pre-wrap break-words text-sm">{{ task.caption }}</p>
      <p v-if="task.instructions" class="whitespace-pre-wrap break-words text-sm text-muted">{{ task.instructions }}</p>
      <a v-if="publicHttpLink(task.target_url)" :href="publicHttpLink(task.target_url)" target="_blank" rel="noopener noreferrer" class="block break-all text-sm text-primary underline">{{ task.target_url }}</a>
      <ul v-if="task.media_urls.length" class="space-y-1 text-sm">
        <li v-for="mediaUrl in task.media_urls" :key="mediaUrl">
          <a v-if="publicHttpLink(mediaUrl)" :href="publicHttpLink(mediaUrl)" target="_blank" rel="noopener noreferrer" class="break-all text-primary underline">{{ mediaUrl }}</a>
        </li>
      </ul>
      <a v-if="publicHttpLink(task.published_url)" :href="publicHttpLink(task.published_url)" target="_blank" rel="noopener noreferrer" class="text-sm text-primary underline">Open published post</a>
      <div class="flex flex-wrap gap-2">
        <UButton size="xs" color="neutral" variant="outline" @click="copy(task.caption, 'Content')">Copy Content</UButton>
        <UButton v-if="task.target_url" size="xs" color="neutral" variant="outline" @click="copy(task.target_url, 'Link')">Copy Link</UButton>
        <UButton v-if="publicHttpLink(task.profile_url)" :to="publicHttpLink(task.profile_url)" target="_blank" rel="noopener noreferrer" size="xs" color="neutral" variant="outline">Open Profile</UButton>
        <template v-if="task.status === 'pending'">
          <UButton size="xs" @click="chooseFinish(task, false)">Mark as Completed</UButton>
          <UButton size="xs" color="error" variant="ghost" @click="chooseFinish(task, true)">Cancel task</UButton>
        </template>
      </div>
      <form v-if="finishTarget?.id === task.id" class="space-y-3 rounded-md border border-default p-3" @submit.prevent="finish">
        <p v-if="cancelTask" class="text-sm">Cancel this task and release its posting slot?</p>
        <label v-else class="block space-y-1 text-sm">
          <span>Published URL</span>
          <UInput v-model="publishedUrl" class="block" type="url" placeholder="https://…" />
        </label>
        <div class="flex flex-wrap gap-2">
          <UButton type="submit" size="sm" :color="cancelTask ? 'error' : 'primary'" :loading="saving">{{ cancelTask ? 'Confirm cancellation' : 'Confirm completion' }}</UButton>
          <UButton size="sm" color="neutral" variant="outline" :disabled="saving" @click="finishTarget = null">Close</UButton>
        </div>
      </form>
    </article>
  </section>
</template>
