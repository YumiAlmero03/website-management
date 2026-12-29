<script setup lang="ts">
import {
  AlertTriangle,
  Bell,
  CheckCheck,
  CheckCircle2,
  ExternalLink,
  Link2Off,
  RefreshCw,
  Search,
  ShieldAlert,
  Trash2,
  Workflow,
} from 'lucide-vue-next'
import type {
  AdminNotificationItem,
  AdminNotificationListResponse,
  NotificationRecheckResponse,
  NotificationSeverity,
  NotificationStatsResponse,
  NotificationStatus,
  NotificationStatusFilter,
  RunBacklinkLiveCheckResponse,
} from '~/types/notifications'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

useHead({ title: 'Notifications · ContentHub AI' })

const { request } = useApiClient()
const uiStore = useUiStore()
const toast = useToast()

const loading = ref(true)
const errorMessage = ref('')
const items = ref<AdminNotificationItem[]>([])
const total = ref(0)
const stats = ref<NotificationStatsResponse>({
  unread_count: 0,
  open_count: 0,
  error_count: 0,
  warning_count: 0,
  removed_count: 0,
  not_found_count: 0,
  inaccessible_count: 0,
  resolved_count: 0,
})

const statusFilter = ref<NotificationStatusFilter>('open')
const severityFilter = ref<NotificationSeverity | 'all'>('all')
const websiteFilter = ref<number | null>(uiStore.selectedWebsiteId)
const searchQuery = ref('')

const runningCheck = ref(false)
const markingAllRead = ref(false)
const busyNotificationId = ref<number | null>(null)
const recheckingId = ref<number | null>(null)

const websiteOptions = computed(() => [
  { label: 'All websites', value: 0 },
  ...uiStore.websitesCatalog.map(site => ({
    label: site.name,
    value: site.id,
  })),
])

const websiteSelectModel = computed({
  get: () => websiteFilter.value ?? 0,
  set: (val: number) => {
    websiteFilter.value = val > 0 ? val : null
  },
})

const statusTabs: Array<{ label: string; value: NotificationStatusFilter }> = [
  { label: 'Open', value: 'open' },
  { label: 'Unread', value: 'unread' },
  { label: 'Resolved', value: 'resolved' },
  { label: 'All', value: 'all' },
]

const severityOptions = [
  { label: 'All severities', value: 'all' },
  { label: 'Errors (Removed / Missing)', value: 'error' },
  { label: 'Warnings (Inaccessible)', value: 'warning' },
]

function verificationBadge(item: AdminNotificationItem): {
  label: string
  color: 'error' | 'warning' | 'neutral' | 'success'
} {
  if (item.status === 'resolved') {
    return { label: 'Resolved', color: 'success' }
  }
  switch (item.verification_status) {
    case 'removed':
      return {
        label: item.http_status ? `Page removed (${item.http_status})` : 'Page removed',
        color: 'error',
      }
    case 'not_found':
      return { label: 'Link missing on page', color: 'error' }
    case 'inaccessible':
      return {
        label: item.http_status ? `Inaccessible (${item.http_status})` : 'Inaccessible',
        color: 'warning',
      }
    case 'verification_failed':
      return { label: 'Check failed', color: 'warning' }
    default:
      return {
        label: item.severity === 'error' ? 'Error' : 'Warning',
        color: item.severity === 'error' ? 'error' : 'warning',
      }
  }
}

async function loadNotifications() {
  loading.value = true
  errorMessage.value = ''
  try {
    const query: Record<string, string | number> = {
      status: statusFilter.value,
      limit: 150,
    }
    if (severityFilter.value !== 'all') query.severity = severityFilter.value
    if (websiteFilter.value !== null) query.website_id = websiteFilter.value
    if (searchQuery.value.trim()) query.search = searchQuery.value.trim()

    const res = await request<AdminNotificationListResponse>('/api/v1/notifications', {
      query,
    })
    items.value = res.items
    total.value = res.total
    stats.value = res.stats
    if (websiteFilter.value === null) {
      uiStore.setUnreadNotificationsCount(res.stats.unread_count)
    }
    else {
      void uiStore.refreshUnreadNotificationsCount()
    }
  }
  catch (err) {
    errorMessage.value = extractErrorMessage(err, 'Could not load notifications.')
  }
  finally {
    loading.value = false
  }
}

async function runBacklinkCheckNow() {
  if (runningCheck.value) return
  runningCheck.value = true
  try {
    const res = await request<RunBacklinkLiveCheckResponse>(
      '/api/v1/notifications/run-backlink-check',
      {
        method: 'POST',
        body: {
          website_id: websiteFilter.value,
          sync_first: true,
          max_records_per_site: 100,
        },
      },
    )
    toast.add({
      title: 'Backlink check completed',
      description: res.summary,
      color: res.total_missing > 0 ? 'warning' : 'success',
    })
    await loadNotifications()
  }
  catch (err) {
    toast.add({
      title: 'Backlink check failed',
      description: extractErrorMessage(err, 'Could not run backlink link existence check.'),
      color: 'error',
    })
  }
  finally {
    runningCheck.value = false
  }
}

async function markAllRead() {
  if (markingAllRead.value || stats.value.unread_count === 0) return
  markingAllRead.value = true
  try {
    const res = await request<{ updated_count: number }>('/api/v1/notifications/mark-all-read', {
      method: 'POST',
      body: {
        website_id: websiteFilter.value,
      },
    })
    toast.add({
      title: 'Notifications marked read',
      description: `${res.updated_count} notification(s) updated.`,
      color: 'success',
    })
    await loadNotifications()
  }
  catch (err) {
    toast.add({
      title: 'Could not mark notifications read',
      description: extractErrorMessage(err),
      color: 'error',
    })
  }
  finally {
    markingAllRead.value = false
  }
}

async function updateStatus(item: AdminNotificationItem, nextStatus: NotificationStatus) {
  if (busyNotificationId.value !== null) return
  busyNotificationId.value = item.id
  try {
    await request(`/api/v1/notifications/${item.id}`, {
      method: 'PATCH',
      body: { status: nextStatus },
    })
    await loadNotifications()
  }
  catch (err) {
    toast.add({
      title: 'Could not update notification',
      description: extractErrorMessage(err),
      color: 'error',
    })
  }
  finally {
    busyNotificationId.value = null
  }
}

async function recheckLink(item: AdminNotificationItem) {
  if (recheckingId.value !== null) return
  recheckingId.value = item.id
  try {
    const res = await request<NotificationRecheckResponse>(
      `/api/v1/notifications/${item.id}/recheck`,
      { method: 'POST' },
    )
    toast.add({
      title: res.verified ? 'Backlink verified live' : 'Backlink still missing',
      description: res.message,
      color: res.verified ? 'success' : 'warning',
    })
    await loadNotifications()
  }
  catch (err) {
    toast.add({
      title: 'Recheck failed',
      description: extractErrorMessage(err, 'Could not recheck this backlink.'),
      color: 'error',
    })
  }
  finally {
    recheckingId.value = null
  }
}

async function removeNotification(item: AdminNotificationItem) {
  if (busyNotificationId.value !== null) return
  busyNotificationId.value = item.id
  try {
    await request(`/api/v1/notifications/${item.id}`, { method: 'DELETE' })
    toast.add({ title: 'Notification removed', color: 'neutral' })
    await loadNotifications()
  }
  catch (err) {
    toast.add({
      title: 'Could not delete notification',
      description: extractErrorMessage(err),
      color: 'error',
    })
  }
  finally {
    busyNotificationId.value = null
  }
}

watch([statusFilter, severityFilter, websiteFilter], () => {
  void loadNotifications()
})

watch(() => uiStore.selectedWebsiteId, (nextSite) => {
  websiteFilter.value = nextSite
})

onMounted(() => {
  void loadNotifications()
})
</script>

<template>
  <div class="space-y-6">
    <!-- Header -->
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <div class="flex items-center gap-2">
          <Bell class="h-5 w-5 text-teal-600 dark:text-teal-400" />
          <h1 class="text-xl font-semibold text-slate-900 dark:text-slate-100">
            Notifications
          </h1>
          <UBadge
            v-if="stats.unread_count > 0"
            color="error"
            variant="solid"
            size="sm"
          >
            {{ stats.unread_count }} unread
          </UBadge>
        </div>
        <p class="mt-1 text-sm text-slate-600 dark:text-slate-400">
          Automated backlink link monitoring alerts for pages or links that no longer exist.
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <UButton
          color="primary"
          :loading="runningCheck"
          :disabled="runningCheck"
          @click="runBacklinkCheckNow"
        >
          <RefreshCw class="mr-1.5 h-4 w-4" :class="{ 'animate-spin': runningCheck }" />
          Check all backlinks now
        </UButton>
        <UButton
          color="neutral"
          variant="outline"
          :loading="markingAllRead"
          :disabled="markingAllRead || stats.unread_count === 0"
          @click="markAllRead"
        >
          <CheckCheck class="mr-1.5 h-4 w-4" />
          Mark all read
        </UButton>
        <UButton
          to="/automation"
          color="neutral"
          variant="ghost"
        >
          <Workflow class="mr-1.5 h-4 w-4" />
          Automation schedule
        </UButton>
      </div>
    </div>

    <!-- Summary KPI cards -->
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
      <div class="rounded-lg border border-slate-200 bg-white p-3.5 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-xs font-medium text-slate-500 dark:text-slate-400">
          Unread Alerts
        </p>
        <p class="mt-1 text-2xl font-semibold text-rose-600 dark:text-rose-400">
          {{ stats.unread_count }}
        </p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3.5 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-xs font-medium text-slate-500 dark:text-slate-400">
          Page Removed (404/410)
        </p>
        <p class="mt-1 text-2xl font-semibold text-rose-600 dark:text-rose-400">
          {{ stats.removed_count }}
        </p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3.5 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-xs font-medium text-slate-500 dark:text-slate-400">
          Link Missing on Page
        </p>
        <p class="mt-1 text-2xl font-semibold text-amber-600 dark:text-amber-400">
          {{ stats.not_found_count }}
        </p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3.5 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-xs font-medium text-slate-500 dark:text-slate-400">
          Inaccessible / Errors
        </p>
        <p class="mt-1 text-2xl font-semibold text-slate-800 dark:text-slate-200">
          {{ stats.inaccessible_count }}
        </p>
      </div>
      <div class="rounded-lg border border-slate-200 bg-white p-3.5 dark:border-slate-800 dark:bg-slate-900">
        <p class="text-xs font-medium text-slate-500 dark:text-slate-400">
          Resolved
        </p>
        <p class="mt-1 text-2xl font-semibold text-emerald-600 dark:text-emerald-400">
          {{ stats.resolved_count }}
        </p>
      </div>
    </div>

    <!-- Filter bar -->
    <div class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
      <div class="flex flex-wrap items-center gap-1.5">
        <button
          v-for="tab in statusTabs"
          :key="tab.value"
          type="button"
          :class="[
            'rounded-md px-3 py-1.5 text-xs font-medium transition-colors',
            statusFilter === tab.value
              ? 'bg-teal-600 text-white'
              : 'bg-slate-100 text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700',
          ]"
          @click="statusFilter = tab.value"
        >
          {{ tab.label }}
        </button>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <USelect
          v-model="websiteSelectModel"
          :items="websiteOptions"
          size="sm"
          class="w-44"
        />
        <USelect
          v-model="severityFilter"
          :items="severityOptions"
          size="sm"
          class="w-48"
        />
        <form class="flex items-center gap-1.5" @submit.prevent="loadNotifications">
          <div class="relative">
            <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <input
              v-model="searchQuery"
              type="search"
              placeholder="Search URL or message..."
              class="h-8 w-52 rounded-md border border-slate-200 bg-slate-50 pr-2.5 pl-8 text-xs text-slate-900 placeholder:text-slate-400 focus:border-teal-500 focus:bg-white focus:outline-none dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            >
          </div>
          <UButton type="submit" size="xs" color="neutral" variant="outline">
            Filter
          </UButton>
        </form>
      </div>
    </div>

    <UAlert
      v-if="errorMessage"
      color="error"
      title="Failed to load notifications"
      :description="errorMessage"
    />

    <!-- Loading skeleton -->
    <div v-if="loading" class="space-y-3">
      <div
        v-for="n in 3"
        :key="n"
        class="h-28 animate-pulse rounded-lg border border-slate-200 bg-slate-100 dark:border-slate-800 dark:bg-slate-900"
      />
    </div>

    <!-- Empty state -->
    <div
      v-else-if="!items.length"
      class="flex flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 bg-white px-6 py-12 text-center dark:border-slate-700 dark:bg-slate-900"
    >
      <CheckCircle2 class="h-10 w-10 text-emerald-500" />
      <h2 class="mt-3 text-base font-medium text-slate-900 dark:text-slate-100">
        {{ statusFilter === 'resolved' ? 'No resolved notifications yet' : 'All monitored backlinks look good' }}
      </h2>
      <p class="mt-1 max-w-md text-sm text-slate-500 dark:text-slate-400">
        {{ statusFilter === 'resolved'
          ? 'Resolved backlink alerts will appear here once links recover or are marked resolved.'
          : 'No missing or broken backlink alerts match your current filters. Click "Check all backlinks now" to run an immediate check.' }}
      </p>
    </div>

    <!-- Notification cards -->
    <div v-else class="space-y-3">
      <article
        v-for="item in items"
        :key="item.id"
        :class="[
          'rounded-lg border bg-white p-4 transition-colors dark:bg-slate-900',
          item.status === 'unread'
            ? 'border-rose-300 bg-rose-50/30 dark:border-rose-800/70 dark:bg-rose-950/20'
            : 'border-slate-200 dark:border-slate-800',
        ]"
      >
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="min-w-0 flex-1 space-y-1.5">
            <div class="flex flex-wrap items-center gap-2">
              <component
                :is="item.status === 'resolved' ? CheckCircle2 : item.severity === 'error' ? Link2Off : AlertTriangle"
                :class="[
                  'h-4 w-4 shrink-0',
                  item.status === 'resolved'
                    ? 'text-emerald-500'
                    : item.severity === 'error'
                      ? 'text-rose-600 dark:text-rose-400'
                      : 'text-amber-600 dark:text-amber-400',
                ]"
              />
              <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
                {{ item.title }}
              </h3>
              <UBadge
                :color="verificationBadge(item).color"
                variant="soft"
                size="xs"
              >
                {{ verificationBadge(item).label }}
              </UBadge>
              <UBadge
                v-if="item.status === 'unread'"
                color="error"
                variant="solid"
                size="xs"
              >
                Unread
              </UBadge>
              <UBadge
                v-if="item.website_name"
                color="neutral"
                variant="outline"
                size="xs"
              >
                {{ item.website_name }}
              </UBadge>
              <span
                v-if="item.occurrences > 1"
                class="text-[11px] font-medium text-slate-500 dark:text-slate-400"
              >
                Detected {{ item.occurrences }}×
              </span>
            </div>

            <p class="text-xs leading-relaxed text-slate-700 dark:text-slate-300">
              {{ item.message }}
            </p>

            <div class="flex flex-wrap gap-x-5 gap-y-1 pt-1 text-xs text-slate-500 dark:text-slate-400">
              <div v-if="item.referring_url" class="flex min-w-0 items-center gap-1">
                <span class="font-medium text-slate-600 dark:text-slate-300">Referring page:</span>
                <a
                  :href="item.referring_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex max-w-md items-center gap-1 truncate text-teal-700 hover:underline dark:text-teal-400"
                >
                  <span class="truncate">{{ item.referring_url }}</span>
                  <ExternalLink class="h-3 w-3 shrink-0" />
                </a>
              </div>
              <div v-if="item.destination_url" class="flex min-w-0 items-center gap-1">
                <span class="font-medium text-slate-600 dark:text-slate-300">Target link:</span>
                <a
                  :href="item.destination_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex max-w-md items-center gap-1 truncate text-slate-600 hover:underline dark:text-slate-300"
                >
                  <span class="truncate">{{ item.destination_url }}</span>
                  <ExternalLink class="h-3 w-3 shrink-0" />
                </a>
              </div>
            </div>

            <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-400">
              <span>Last detected: {{ formatDateTime(item.last_detected_at) }}</span>
              <span v-if="item.metadata_json?.platform_key">
                Platform: {{ item.metadata_json.platform_key }}
              </span>
              <span v-if="item.metadata_json?.medium_account_name">
                Medium: {{ item.metadata_json.medium_account_name }}
              </span>
              <span v-if="item.resolved_at">
                Resolved: {{ formatDateTime(item.resolved_at) }}
              </span>
            </div>
          </div>

          <div class="flex shrink-0 flex-wrap items-center gap-1.5">
            <UButton
              v-if="item.backlink_record_id"
              size="xs"
              color="primary"
              variant="soft"
              :loading="recheckingId === item.id"
              :disabled="recheckingId !== null || busyNotificationId !== null"
              @click="recheckLink(item)"
            >
              <RefreshCw class="mr-1 h-3.5 w-3.5" />
              Recheck link
            </UButton>
            <UButton
              v-if="item.status === 'unread'"
              size="xs"
              color="neutral"
              variant="outline"
              :disabled="busyNotificationId !== null"
              @click="updateStatus(item, 'read')"
            >
              Mark read
            </UButton>
            <UButton
              v-if="item.status !== 'resolved'"
              size="xs"
              color="success"
              variant="soft"
              :disabled="busyNotificationId !== null"
              @click="updateStatus(item, 'resolved')"
            >
              <CheckCircle2 class="mr-1 h-3.5 w-3.5" />
              Resolve
            </UButton>
            <UButton
              v-else
              size="xs"
              color="neutral"
              variant="outline"
              :disabled="busyNotificationId !== null"
              @click="updateStatus(item, 'unread')"
            >
              Reopen
            </UButton>
            <UButton
              v-if="item.action_url"
              :to="item.action_url"
              size="xs"
              color="neutral"
              variant="ghost"
            >
              <ShieldAlert class="mr-1 h-3.5 w-3.5" />
              Backlink Bank
            </UButton>
            <UButton
              size="xs"
              color="error"
              variant="ghost"
              :disabled="busyNotificationId !== null"
              aria-label="Delete notification"
              @click="removeNotification(item)"
            >
              <Trash2 class="h-3.5 w-3.5" />
            </UButton>
          </div>
        </div>
      </article>
    </div>
  </div>
</template>
