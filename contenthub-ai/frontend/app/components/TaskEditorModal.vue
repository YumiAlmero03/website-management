<script setup lang="ts">
import type { Website } from '~/types/api'
import type {
  AdminTask,
  AdminTaskCreateInput,
  AdminTaskUpdateInput,
  TaskCategory,
  TaskPriority,
  TaskStatus,
} from '~/types/tasks'
import { extractErrorMessage } from '~/utils/format'
import {
  TASK_CATEGORY_OPTIONS,
  TASK_PRIORITY_OPTIONS,
  TASK_QUICK_LINKS,
  isoToManilaInput,
  manilaInputToIso,
  validateTaskActionUrl,
} from '~/utils/tasks'

const props = withDefaults(
  defineProps<{
    open: boolean
    editingTask?: AdminTask | null
    websites?: Website[]
    defaultWebsiteId?: number | null
  }>(),
  {
    editingTask: null,
    websites: () => [],
    defaultWebsiteId: null,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: [task: AdminTask]
}>()

const tasksApi = useTasksApi()
const toast = useToast()

const isOpen = computed({
  get: () => props.open,
  set: (value: boolean) => emit('update:open', value),
})

const isEditMode = computed(() => Boolean(props.editingTask))
const modalTitle = computed(() => (isEditMode.value ? 'Edit Task' : 'Add Task'))

const title = ref('')
const description = ref('')
const notes = ref('')
const priority = ref<TaskPriority>('normal')
const category = ref<TaskCategory>('general')
const status = ref<TaskStatus>('pending')
const websiteId = ref<number | null>(null)
const actionUrl = ref('')
const dueAtLocal = ref('')
const saving = ref(false)
const formError = ref('')

const availableWebsites = computed(() =>
  props.websites.filter(site => site.status !== 'archived' || site.id === websiteId.value),
)

function resetForm() {
  formError.value = ''
  if (props.editingTask) {
    title.value = props.editingTask.title
    description.value = props.editingTask.description || ''
    notes.value = props.editingTask.notes || ''
    priority.value = props.editingTask.priority
    category.value = props.editingTask.category
    status.value = props.editingTask.status
    websiteId.value = props.editingTask.website_id
    actionUrl.value = props.editingTask.action_url || ''
    dueAtLocal.value = isoToManilaInput(props.editingTask.due_at)
  }
  else {
    title.value = ''
    description.value = ''
    notes.value = ''
    priority.value = 'normal'
    category.value = 'general'
    status.value = 'pending'
    websiteId.value = props.defaultWebsiteId ?? null
    actionUrl.value = ''
    dueAtLocal.value = ''
  }
}

watch(
  () => [props.open, props.editingTask],
  ([open]) => {
    if (open) resetForm()
  },
  { immediate: true },
)

async function submit() {
  if (saving.value) return
  formError.value = ''

  const cleanedTitle = title.value.trim()
  if (!cleanedTitle) {
    formError.value = 'Task title is required.'
    return
  }

  const linkError = validateTaskActionUrl(actionUrl.value)
  if (linkError) {
    formError.value = linkError
    return
  }

  const dueIso = dueAtLocal.value.trim() ? manilaInputToIso(dueAtLocal.value) : null
  if (dueAtLocal.value.trim() && !dueIso) {
    formError.value = 'Enter a valid due date and time.'
    return
  }

  saving.value = true
  try {
    let saved: AdminTask
    if (props.editingTask) {
      const payload: AdminTaskUpdateInput = {
        title: cleanedTitle,
        description: description.value.trim() || null,
        notes: notes.value.trim() || null,
        status: status.value,
        priority: priority.value,
        category: category.value,
        website_id: websiteId.value,
        action_url: actionUrl.value.trim() || null,
        due_at: dueIso,
      }
      saved = await tasksApi.update(props.editingTask.id, payload)
      toast.add({ title: 'Task updated', color: 'success' })
    }
    else {
      const payload: AdminTaskCreateInput = {
        title: cleanedTitle,
        description: description.value.trim() || null,
        notes: notes.value.trim() || null,
        priority: priority.value,
        category: category.value,
        source: 'manual',
        website_id: websiteId.value,
        action_url: actionUrl.value.trim() || null,
        due_at: dueIso,
      }
      saved = await tasksApi.create(payload)
      toast.add({ title: 'Task added', color: 'success' })
    }
    isOpen.value = false
    emit('saved', saved)
  }
  catch (err) {
    const message = extractErrorMessage(err, 'Could not save task.')
    formError.value = message
    toast.add({ title: 'Could not save task', description: message, color: 'error' })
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
          <label for="task-title" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
            Title *
          </label>
          <UInput
            id="task-title"
            v-model="title"
            placeholder="e.g., Generate Editorial Planner this week"
            required
            class="w-full"
          />
        </div>

        <div>
          <label for="task-description" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
            Details
          </label>
          <UTextarea
            id="task-description"
            v-model="description"
            :rows="2"
            placeholder="What needs to be checked or done?"
            class="w-full"
          />
        </div>

        <div>
          <label for="task-notes" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
            Shared Notes (editable by you &amp; assistant)
          </label>
          <UTextarea
            id="task-notes"
            v-model="notes"
            :rows="3"
            placeholder="Progress updates, error observations, or follow-up notes..."
            class="w-full"
          />
        </div>

        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label for="task-priority" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
              Priority
            </label>
            <select
              id="task-priority"
              v-model="priority"
              class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs dark:border-slate-700 dark:bg-slate-950"
            >
              <option
                v-for="opt in TASK_PRIORITY_OPTIONS"
                :key="opt.value"
                :value="opt.value"
              >
                {{ opt.label }}
              </option>
            </select>
          </div>

          <div>
            <label for="task-category" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
              Category
            </label>
            <select
              id="task-category"
              v-model="category"
              class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs dark:border-slate-700 dark:bg-slate-950"
            >
              <option
                v-for="opt in TASK_CATEGORY_OPTIONS"
                :key="opt.value"
                :value="opt.value"
              >
                {{ opt.label }}
              </option>
            </select>
          </div>
        </div>

        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label for="task-website" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
              Website (optional)
            </label>
            <select
              id="task-website"
              v-model="websiteId"
              class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs dark:border-slate-700 dark:bg-slate-950"
            >
              <option :value="null">All / No specific website</option>
              <option
                v-for="site in availableWebsites"
                :key="site.id"
                :value="site.id"
              >
                {{ site.name }}
              </option>
            </select>
          </div>

          <div>
            <label for="task-due" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
              Due Date &amp; Time (Asia/Manila)
            </label>
            <input
              id="task-due"
              v-model="dueAtLocal"
              type="datetime-local"
              class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs dark:border-slate-700 dark:bg-slate-950"
            >
          </div>
        </div>

        <div>
          <label for="task-action-url" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
            Quick Link (optional internal page)
          </label>
          <UInput
            id="task-action-url"
            v-model="actionUrl"
            placeholder="/editorial-planner"
            class="w-full"
          />
          <div class="mt-1.5 flex flex-wrap gap-1">
            <button
              v-for="preset in TASK_QUICK_LINKS"
              :key="preset.path"
              type="button"
              class="rounded border border-slate-200 px-1.5 py-0.5 text-[11px] text-slate-600 hover:border-teal-400 hover:text-teal-700 dark:border-slate-700 dark:text-slate-300 dark:hover:border-teal-600 dark:hover:text-teal-300"
              @click="actionUrl = preset.path"
            >
              {{ preset.label }}
            </button>
          </div>
        </div>

        <div v-if="isEditMode">
          <label for="task-status" class="mb-1 block font-medium text-slate-700 dark:text-slate-200">
            Status
          </label>
          <select
            id="task-status"
            v-model="status"
            class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs dark:border-slate-700 dark:bg-slate-950"
          >
            <option value="pending">Pending</option>
            <option value="done">Done</option>
          </select>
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
          <UButton type="submit" color="primary" size="sm" :loading="saving">
            {{ isEditMode ? 'Save Changes' : 'Add Task' }}
          </UButton>
        </div>
      </form>
    </template>
  </UModal>
</template>
