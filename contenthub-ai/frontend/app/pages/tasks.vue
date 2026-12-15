<script setup lang="ts">
import {
  AlertCircle,
  ArrowUpRight,
  CheckCircle2,
  Circle,
  Clock,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  Trash2,
} from 'lucide-vue-next'
import type {
  AdminTask,
  AdminTaskCounts,
  TaskCategory,
  TaskSource,
} from '~/types/tasks'
import { extractErrorMessage, formatDateTime } from '~/utils/format'
import {
  TASK_CATEGORY_LABELS,
  TASK_CATEGORY_OPTIONS,
  TASK_PRIORITY_LABELS,
  TASK_SOURCE_LABELS,
  TASK_TIMEZONE,
  isTaskOverdue,
} from '~/utils/tasks'

const tasksApi = useTasksApi()
const uiStore = useUiStore()
const toast = useToast()

const pendingTasks = ref<AdminTask[]>([])
const doneTasks = ref<AdminTask[]>([])
const counts = ref<AdminTaskCounts>({
  pending: 0,
  done: 0,
  high_priority: 0,
  manual: 0,
  system: 0,
  assistant: 0,
})
const syncedAt = ref<string | null>(null)

const loading = ref(true)
const syncing = ref(false)
const busyTaskId = ref<number | null>(null)
const errorMessage = ref('')

const searchQuery = ref('')
const sourceFilter = ref<'all' | TaskSource>('all')
const categoryFilter = ref<'all' | TaskCategory>('all')
const websiteFilter = ref<string>('all')

const editorOpen = ref(false)
const editingTask = ref<AdminTask | null>(null)
const deleteTarget = ref<AdminTask | null>(null)
const deleteOpen = ref(false)
const deleting = ref(false)

let requestVersion = 0

const hasActiveFilters = computed(() =>
  Boolean(
    searchQuery.value.trim()
    || sourceFilter.value !== 'all'
    || categoryFilter.value !== 'all'
    || websiteFilter.value !== 'all',
  ),
)

function priorityBadgeColor(priority: AdminTask['priority']): 'error' | 'neutral' | 'info' {
  if (priority === 'high') return 'error'
  if (priority === 'low') return 'info'
  return 'neutral'
}

function sourceBadgeColor(source: TaskSource): 'primary' | 'warning' | 'secondary' {
  if (source === 'system') return 'warning'
  if (source === 'assistant') return 'secondary'
  return 'primary'
}

async function loadTasks(sync = true) {
  const version = ++requestVersion
  if (!pendingTasks.value.length && !doneTasks.value.length) {
    loading.value = true
  }
  if (sync) syncing.value = true
  errorMessage.value = ''

  try {
    const res = await tasksApi.list({
      sync,
      website_id: websiteFilter.value !== 'all' ? Number(websiteFilter.value) : null,
      source: sourceFilter.value !== 'all' ? sourceFilter.value : null,
      category: categoryFilter.value !== 'all' ? categoryFilter.value : null,
      search: searchQuery.value.trim() || null,
    })
    if (version !== requestVersion) return
    pendingTasks.value = res.pending
    doneTasks.value = res.done
    counts.value = res.counts
    syncedAt.value = res.synced_at
    uiStore.setPendingTasksCount(res.counts.pending)
  }
  catch (err) {
    if (version === requestVersion) {
      errorMessage.value = extractErrorMessage(err, 'Failed to load tasks.')
    }
  }
  finally {
    if (version === requestVersion) {
      loading.value = false
      syncing.value = false
    }
  }
}

async function handleManualSync() {
  if (syncing.value) return
  syncing.value = true
  try {
    const res = await tasksApi.sync()
    await loadTasks(false)
    toast.add({
      title: 'System checks synced',
      description: `${res.created} added, ${res.resolved} resolved, ${res.pending_count} pending.`,
      color: 'success',
    })
  }
  catch (err) {
    toast.add({
      title: 'Could not sync system checks',
      description: extractErrorMessage(err),
      color: 'error',
    })
  }
  finally {
    syncing.value = false
  }
}

function openCreateModal() {
  editingTask.value = null
  editorOpen.value = true
}

function openEditModal(task: AdminTask) {
  editingTask.value = task
  editorOpen.value = true
}

function confirmDelete(task: AdminTask) {
  deleteTarget.value = task
  deleteOpen.value = true
}

async function toggleTaskStatus(task: AdminTask) {
  if (busyTaskId.value !== null) return
  const nextStatus = task.status === 'pending' ? 'done' : 'pending'
  busyTaskId.value = task.id
  try {
    await tasksApi.update(task.id, { status: nextStatus })
    toast.add({
      title: nextStatus === 'done' ? 'Task marked done' : 'Task moved back to pending',
      color: 'success',
    })
    await loadTasks(false)
  }
  catch (err) {
    toast.add({
      title: 'Could not update task',
      description: extractErrorMessage(err),
      color: 'error',
    })
  }
  finally {
    busyTaskId.value = null
  }
}

async function executeDelete() {
  const target = deleteTarget.value
  if (!target || deleting.value) return
  deleting.value = true
  try {
    await tasksApi.remove(target.id)
    deleteOpen.value = false
    deleteTarget.value = null
    toast.add({ title: 'Task deleted', color: 'success' })
    await loadTasks(false)
  }
  catch (err) {
    toast.add({
      title: 'Could not delete task',
      description: extractErrorMessage(err),
      color: 'error',
    })
  }
  finally {
    deleting.value = false
  }
}

function clearFilters() {
  searchQuery.value = ''
  sourceFilter.value = 'all'
  categoryFilter.value = 'all'
  websiteFilter.value = 'all'
}

watch([sourceFilter, categoryFilter, websiteFilter], () => {
  void loadTasks(false)
})

let searchDebounce: ReturnType<typeof setTimeout> | null = null
watch(searchQuery, () => {
  if (searchDebounce) clearTimeout(searchDebounce)
  searchDebounce = setTimeout(() => {
    void loadTasks(false)
  }, 250)
})

onMounted(() => {
  if (uiStore.selectedWebsiteId !== null) {
    websiteFilter.value = String(uiStore.selectedWebsiteId)
  }
  void uiStore.refreshGlobalSelectors()
  void loadTasks(true)
})
</script>

<template>
  <div class="space-y-6">
    <!-- Header -->
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold text-slate-900 dark:text-slate-100">
          Tasks
        </h1>
        <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
          Checklist of manual reminders, live database checks (weekly planners &amp; errors), and shared tasks editable by you or your assistant.
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <UButton
          color="neutral"
          variant="outline"
          size="sm"
          :loading="syncing"
          @click="handleManualSync"
        >
          <RefreshCw class="mr-1.5 h-3.5 w-3.5" />
          Sync Checks
        </UButton>
        <UButton
          color="primary"
          size="sm"
          @click="openCreateModal"
        >
          <Plus class="mr-1.5 h-3.5 w-3.5" />
          Add Task
        </UButton>
      </div>
    </div>

    <!-- Summary strip -->
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <div class="rounded-lg border border-slate-200 bg-white px-4 py-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
          Pending
        </p>
        <p class="mt-1 text-2xl font-semibold text-slate-900 dark:text-slate-100">
          {{ counts.pending }}
        </p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white px-4 py-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] font-medium uppercase tracking-wide text-rose-600 dark:text-rose-400">
          High Priority
        </p>
        <p class="mt-1 text-2xl font-semibold text-rose-600 dark:text-rose-400">
          {{ counts.high_priority }}
        </p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white px-4 py-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] font-medium uppercase tracking-wide text-emerald-600 dark:text-emerald-400">
          Done
        </p>
        <p class="mt-1 text-2xl font-semibold text-emerald-600 dark:text-emerald-400">
          {{ counts.done }}
        </p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white px-4 py-3 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-[11px] font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
          Sources
        </p>
        <p class="mt-1.5 text-xs text-slate-600 dark:text-slate-300">
          {{ counts.manual }} manual · {{ counts.system }} system · {{ counts.assistant }} assistant
        </p>
      </div>
    </div>

    <!-- Filters -->
    <div class="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
      <UInput
        v-model="searchQuery"
        placeholder="Search tasks, errors, or notes..."
        size="sm"
        class="w-full sm:w-64"
      />
      <select
        v-model="sourceFilter"
        aria-label="Filter tasks by source"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-200"
      >
        <option value="all">All Sources</option>
        <option value="manual">Manual</option>
        <option value="system">System Check</option>
        <option value="assistant">Assistant</option>
      </select>
      <select
        v-model="categoryFilter"
        aria-label="Filter tasks by category"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-200"
      >
        <option value="all">All Categories</option>
        <option
          v-for="opt in TASK_CATEGORY_OPTIONS"
          :key="opt.value"
          :value="opt.value"
        >
          {{ opt.label }}
        </option>
      </select>
      <select
        v-model="websiteFilter"
        aria-label="Filter tasks by website"
        class="h-8 rounded-md border border-slate-200 bg-white px-2.5 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-200"
      >
        <option value="all">All Websites</option>
        <option
          v-for="site in uiStore.websitesCatalog"
          :key="site.id"
          :value="String(site.id)"
        >
          {{ site.name }}
        </option>
      </select>
      <UButton
        v-if="hasActiveFilters"
        color="neutral"
        variant="ghost"
        size="xs"
        @click="clearFilters"
      >
        Reset
      </UButton>
      <span
        v-if="syncedAt"
        class="ml-auto text-[11px] text-slate-400 dark:text-slate-500"
      >
        Synced {{ formatDateTime(syncedAt, TASK_TIMEZONE) }}
      </span>
    </div>

    <AppErrorState
      v-if="errorMessage && !loading"
      title="Could not load tasks"
      :message="errorMessage"
      retryable
      @retry="loadTasks(true)"
    />

    <div
      v-else-if="loading"
      class="space-y-3"
    >
      <div
        v-for="idx in 4"
        :key="idx"
        class="rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
      >
        <USkeleton class="h-4 w-56" />
        <USkeleton class="mt-2 h-3 w-80" />
      </div>
    </div>

    <template v-else>
      <!-- SECTION 1: PENDING -->
      <section aria-labelledby="tasks-pending-heading" class="space-y-3">
        <div class="flex items-center justify-between">
          <div class="flex items-center gap-2">
            <span class="h-2.5 w-2.5 rounded-full bg-amber-500" aria-hidden="true" />
            <h2
              id="tasks-pending-heading"
              class="text-sm font-semibold text-slate-900 dark:text-slate-100"
            >
              Pending
            </h2>
            <UBadge color="warning" variant="subtle" size="sm">
              {{ pendingTasks.length }}
            </UBadge>
          </div>
        </div>

        <div
          v-if="pendingTasks.length === 0"
          class="rounded-lg border border-dashed border-slate-300 bg-white p-6 text-center dark:border-slate-700 dark:bg-slate-900"
        >
          <p class="text-sm font-medium text-slate-700 dark:text-slate-200">
            No pending tasks
          </p>
          <p class="mt-1 text-xs text-slate-500 dark:text-slate-400">
            {{ hasActiveFilters ? 'No pending tasks match your current filters.' : 'Everything checked out! Add a manual task or run Sync Checks anytime.' }}
          </p>
        </div>

        <div v-else class="space-y-2.5">
          <article
            v-for="task in pendingTasks"
            :key="task.id"
            class="rounded-lg border border-slate-200 bg-white p-4 transition-colors hover:border-slate-300 dark:border-slate-800 dark:bg-slate-900 dark:hover:border-slate-700"
          >
            <div class="flex items-start gap-3">
              <button
                type="button"
                class="mt-0.5 shrink-0 text-slate-400 transition-colors hover:text-emerald-600 disabled:opacity-50 dark:text-slate-500 dark:hover:text-emerald-400"
                :aria-label="`Mark '${task.title}' as done`"
                :disabled="busyTaskId === task.id"
                @click="toggleTaskStatus(task)"
              >
                <Circle class="h-5 w-5" />
              </button>

              <div class="min-w-0 flex-1 space-y-1.5">
                <div class="flex flex-wrap items-center gap-1.5">
                  <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
                    {{ task.title }}
                  </h3>
                  <UBadge :color="priorityBadgeColor(task.priority)" variant="subtle" size="xs">
                    {{ TASK_PRIORITY_LABELS[task.priority] }}
                  </UBadge>
                  <UBadge :color="sourceBadgeColor(task.source)" variant="subtle" size="xs">
                    {{ TASK_SOURCE_LABELS[task.source] }}
                  </UBadge>
                  <UBadge color="neutral" variant="outline" size="xs">
                    {{ TASK_CATEGORY_LABELS[task.category] }}
                  </UBadge>
                  <UBadge
                    v-if="task.website_name"
                    color="neutral"
                    variant="subtle"
                    size="xs"
                  >
                    {{ task.website_name }}
                  </UBadge>
                </div>

                <p
                  v-if="task.description"
                  class="whitespace-pre-line text-xs text-slate-600 dark:text-slate-300"
                >
                  {{ task.description }}
                </p>

                <div
                  v-if="task.notes"
                  class="rounded-md border border-slate-200/80 bg-slate-50 px-3 py-2 text-xs text-slate-700 dark:border-slate-700/80 dark:bg-slate-800/60 dark:text-slate-200"
                >
                  <span class="font-medium text-slate-500 dark:text-slate-400">Notes: </span>
                  <span class="whitespace-pre-line">{{ task.notes }}</span>
                </div>

                <div class="flex flex-wrap items-center gap-x-3 gap-y-1 pt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
                  <span>#{{ task.id }}</span>
                  <span>Added by {{ task.created_by_label }}</span>
                  <span v-if="task.updated_by_label && task.updated_by_label !== task.created_by_label">
                    Updated by {{ task.updated_by_label }}
                  </span>
                  <span
                    v-if="task.due_at"
                    :class="[
                      'inline-flex items-center gap-1',
                      isTaskOverdue(task) ? 'font-medium text-rose-600 dark:text-rose-400' : '',
                    ]"
                  >
                    <AlertCircle v-if="isTaskOverdue(task)" class="h-3 w-3" />
                    <Clock v-else class="h-3 w-3" />
                    Due {{ formatDateTime(task.due_at, TASK_TIMEZONE) }}
                  </span>
                </div>
              </div>

              <div class="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
                <UButton
                  v-if="task.action_url"
                  :to="task.action_url"
                  color="primary"
                  variant="soft"
                  size="xs"
                >
                  Open
                  <ArrowUpRight class="ml-1 h-3.5 w-3.5" />
                </UButton>
                <UButton
                  color="success"
                  variant="soft"
                  size="xs"
                  :loading="busyTaskId === task.id"
                  @click="toggleTaskStatus(task)"
                >
                  Mark Done
                </UButton>
                <UButton
                  color="neutral"
                  variant="ghost"
                  size="xs"
                  :aria-label="`Edit '${task.title}'`"
                  @click="openEditModal(task)"
                >
                  <Pencil class="h-3.5 w-3.5" />
                </UButton>
                <UButton
                  color="error"
                  variant="ghost"
                  size="xs"
                  :aria-label="`Delete '${task.title}'`"
                  @click="confirmDelete(task)"
                >
                  <Trash2 class="h-3.5 w-3.5" />
                </UButton>
              </div>
            </div>
          </article>
        </div>
      </section>

      <!-- SECTION 2: DONE -->
      <section aria-labelledby="tasks-done-heading" class="space-y-3 pt-2">
        <div class="flex items-center justify-between">
          <div class="flex items-center gap-2">
            <span class="h-2.5 w-2.5 rounded-full bg-emerald-500" aria-hidden="true" />
            <h2
              id="tasks-done-heading"
              class="text-sm font-semibold text-slate-900 dark:text-slate-100"
            >
              Done
            </h2>
            <UBadge color="success" variant="subtle" size="sm">
              {{ doneTasks.length }}
            </UBadge>
          </div>
        </div>

        <div
          v-if="doneTasks.length === 0"
          class="rounded-lg border border-dashed border-slate-200 bg-white/60 p-5 text-center dark:border-slate-800 dark:bg-slate-900/50"
        >
          <p class="text-xs text-slate-500 dark:text-slate-400">
            Completed tasks will appear here once checked off or resolved automatically.
          </p>
        </div>

        <div v-else class="space-y-2">
          <article
            v-for="task in doneTasks"
            :key="task.id"
            class="rounded-lg border border-slate-200/80 bg-slate-50/70 p-3.5 dark:border-slate-800 dark:bg-slate-900/60"
          >
            <div class="flex items-start gap-3">
              <button
                type="button"
                class="mt-0.5 shrink-0 text-emerald-600 transition-colors hover:text-amber-600 disabled:opacity-50 dark:text-emerald-400 dark:hover:text-amber-400"
                :aria-label="`Reopen '${task.title}'`"
                :disabled="busyTaskId === task.id"
                @click="toggleTaskStatus(task)"
              >
                <CheckCircle2 class="h-5 w-5" />
              </button>

              <div class="min-w-0 flex-1 space-y-1">
                <div class="flex flex-wrap items-center gap-1.5">
                  <h3 class="text-sm font-medium text-slate-500 line-through dark:text-slate-400">
                    {{ task.title }}
                  </h3>
                  <UBadge :color="sourceBadgeColor(task.source)" variant="subtle" size="xs">
                    {{ TASK_SOURCE_LABELS[task.source] }}
                  </UBadge>
                  <UBadge color="neutral" variant="outline" size="xs">
                    {{ TASK_CATEGORY_LABELS[task.category] }}
                  </UBadge>
                  <UBadge
                    v-if="task.website_name"
                    color="neutral"
                    variant="subtle"
                    size="xs"
                  >
                    {{ task.website_name }}
                  </UBadge>
                </div>

                <p
                  v-if="task.description"
                  class="text-xs text-slate-500 dark:text-slate-400"
                >
                  {{ task.description }}
                </p>

                <p
                  v-if="task.notes"
                  class="whitespace-pre-line text-xs text-slate-600 dark:text-slate-300"
                >
                  <span class="font-medium text-slate-500 dark:text-slate-400">Notes: </span>
                  {{ task.notes }}
                </p>

                <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-400 dark:text-slate-500">
                  <span>#{{ task.id }}</span>
                  <span v-if="task.completed_at">
                    Completed {{ formatDateTime(task.completed_at, TASK_TIMEZONE) }}
                  </span>
                  <span v-if="task.updated_by_label">
                    by {{ task.updated_by_label }}
                  </span>
                </div>
              </div>

              <div class="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
                <UButton
                  v-if="task.action_url"
                  :to="task.action_url"
                  color="neutral"
                  variant="ghost"
                  size="xs"
                >
                  Open
                  <ArrowUpRight class="ml-1 h-3.5 w-3.5" />
                </UButton>
                <UButton
                  color="neutral"
                  variant="outline"
                  size="xs"
                  :loading="busyTaskId === task.id"
                  @click="toggleTaskStatus(task)"
                >
                  <RotateCcw class="mr-1 h-3 w-3" />
                  Reopen
                </UButton>
                <UButton
                  color="neutral"
                  variant="ghost"
                  size="xs"
                  :aria-label="`Edit '${task.title}'`"
                  @click="openEditModal(task)"
                >
                  <Pencil class="h-3.5 w-3.5" />
                </UButton>
                <UButton
                  color="error"
                  variant="ghost"
                  size="xs"
                  :aria-label="`Delete '${task.title}'`"
                  @click="confirmDelete(task)"
                >
                  <Trash2 class="h-3.5 w-3.5" />
                </UButton>
              </div>
            </div>
          </article>
        </div>
      </section>
    </template>

    <!-- Add / Edit Modal -->
    <TaskEditorModal
      v-model:open="editorOpen"
      :editing-task="editingTask"
      :websites="uiStore.websitesCatalog"
      :default-website-id="websiteFilter !== 'all' ? Number(websiteFilter) : uiStore.selectedWebsiteId"
      @saved="loadTasks(false)"
    />

    <!-- Delete Confirmation Modal -->
    <UModal v-model:open="deleteOpen" title="Delete Task">
      <template #body>
        <div class="space-y-4 text-xs">
          <p class="text-slate-600 dark:text-slate-300">
            Delete <span class="font-semibold text-slate-900 dark:text-slate-100">{{ deleteTarget?.title }}</span>?
          </p>
          <p
            v-if="deleteTarget?.source === 'system'"
            class="rounded-md bg-amber-50 p-2.5 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200"
          >
            This is a system check task. If the underlying issue is still open, marking it Done instead of deleting keeps it from reappearing on the next sync.
          </p>
          <div class="flex justify-end gap-2">
            <UButton
              color="neutral"
              variant="outline"
              size="sm"
              :disabled="deleting"
              @click="deleteOpen = false"
            >
              Cancel
            </UButton>
            <UButton
              color="error"
              size="sm"
              :loading="deleting"
              @click="executeDelete"
            >
              Delete Task
            </UButton>
          </div>
        </div>
      </template>
    </UModal>
  </div>
</template>
