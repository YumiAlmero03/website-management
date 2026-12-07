<script setup lang="ts">
import {
  CalendarCheck2,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  RefreshCw,
  Sparkles,
  Trash2,
} from 'lucide-vue-next'
import type { SocialPostListResponse, Website, WebsiteListResponse } from '~/types/api'
import type { ManualPostingTask, Medium, MediumCategory } from '~/types/mediums'
import { extractErrorMessage, formatDateTime } from '~/utils/format'
import { publicHttpLink } from '~/utils/mediums'
import {
  groupCardsByDay,
  isCardRemovable,
  mapManualTaskToPlannerCard,
  mapSocialPostToPlannerCard,
  mapTopicToPlannerCard,
  PLANNER_TIMEZONE,
  summarizeCardCounts,
  getWeekBounds,
  type PlannerArticleSummary,
  type PlannerContentType,
  type PlannerEditorialTopic,
  type PlannerStatusBucket,
  type WeeklyPlannerCard,
} from '~/utils/weeklyPlanner'

const CATEGORY_CARD_CLASSES: Record<MediumCategory, string> = {
  editorial: 'border-blue-200 bg-blue-50/75 hover:border-blue-400 dark:border-blue-900/70 dark:bg-blue-950/35 dark:hover:border-blue-700',
  social: 'border-emerald-200 bg-emerald-50/75 hover:border-emerald-400 dark:border-emerald-900/70 dark:bg-emerald-950/35 dark:hover:border-emerald-700',
  manual: 'border-amber-200 bg-amber-50/75 hover:border-amber-400 dark:border-amber-900/70 dark:bg-amber-950/35 dark:hover:border-amber-700',
}

const CATEGORY_BADGE_COLORS: Record<MediumCategory, 'info' | 'success' | 'warning'> = {
  editorial: 'info',
  social: 'success',
  manual: 'warning',
}

const STATUS_BADGE_COLORS: Record<PlannerStatusBucket, 'warning' | 'info' | 'primary' | 'success' | 'error'> = {
  pending_review: 'warning',
  approved: 'info',
  scheduled: 'primary',
  published: 'success',
  failed: 'error',
}

const { request } = useApiClient()
const mediumApi = useMediumsApi()
const uiStore = useUiStore()
const router = useRouter()
const toast = useToast()

const weekOffset = ref(0)
const websiteFilter = ref<string>('all')
const mediumFilter = ref<string>('all')
const categoryFilter = ref<'all' | MediumCategory>('all')
const contentTypeFilter = ref<'all' | PlannerContentType>('all')
const statusFilter = ref<'all' | PlannerStatusBucket>('all')
const showUnscheduled = ref(false)

const loading = ref(true)
const generating = ref(false)
const approving = ref(false)
const actionBusy = ref(false)
const removingCardUid = ref<string | null>(null)
const errorMessage = ref('')

const websites = ref<Website[]>([])
const mediums = ref<Medium[]>([])
const allCards = ref<WeeklyPlannerCard[]>([])

const selectedTopicCard = ref<WeeklyPlannerCard | null>(null)
const topicModalOpen = ref(false)
const selectedManualCard = ref<WeeklyPlannerCard | null>(null)
const manualModalOpen = ref(false)
const manualPublishedUrl = ref('')
const manualCancelConfirm = ref(false)

let loadVersion = 0

const weekBounds = computed(() => getWeekBounds(undefined, weekOffset.value))

const activeWebsites = computed(() =>
  websites.value.filter(site => site.status !== 'archived'),
)

const websiteOptions = computed(() => [
  { label: 'All websites', value: 'all' },
  ...activeWebsites.value.map(site => ({
    label: site.name,
    value: String(site.id),
  })),
])

const availableMediums = computed(() =>
  mediums.value.filter(item => !item.is_archived),
)

const mediumOptions = computed(() => [
  { label: 'All mediums', value: 'all' },
  ...availableMediums.value.map(item => ({
    label: `${item.account_name} · ${item.platform_name}`,
    value: String(item.id),
  })),
])

const baseFilteredCards = computed(() =>
  allCards.value.filter((card) => {
    if (websiteFilter.value !== 'all' && String(card.websiteId) !== websiteFilter.value) return false
    if (mediumFilter.value !== 'all' && String(card.mediumId ?? '') !== mediumFilter.value) return false
    if (categoryFilter.value !== 'all' && card.category !== categoryFilter.value) return false
    if (contentTypeFilter.value !== 'all' && card.contentType !== contentTypeFilter.value) return false
    return true
  }),
)

const weekDateKeys = computed(() => new Set(weekBounds.value.days.map(day => day.dateKey)))

const weekScopedCards = computed(() =>
  baseFilteredCards.value.filter(card => card.dateKey !== null && weekDateKeys.value.has(card.dateKey)),
)

const unscheduledCards = computed(() =>
  baseFilteredCards.value.filter((card) => {
    if (card.dateKey !== null) return false
    if (statusFilter.value !== 'all' && card.statusBucket !== statusFilter.value) return false
    return true
  }),
)

const statusCounts = computed(() => summarizeCardCounts(weekScopedCards.value))

const visibleWeekCards = computed(() =>
  statusFilter.value === 'all'
    ? weekScopedCards.value
    : weekScopedCards.value.filter(card => card.statusBucket === statusFilter.value),
)

const groupedCalendar = computed(() => groupCardsByDay(visibleWeekCards.value, weekBounds.value.days))

const approvableCards = computed(() =>
  visibleWeekCards.value.filter(card => card.approvable),
)

async function fetchAllSocialPostsForWeek(
  startIso: string,
  endIso: string,
  selectedWebsiteId?: number,
): Promise<SocialPostListResponse['items']> {
  const collected: SocialPostListResponse['items'] = []
  let currentPage = 1
  let totalPages = 1

  while (currentPage <= totalPages && currentPage <= 4) {
    const res = await request<SocialPostListResponse>('/api/v1/social-posts', {
      query: {
        website_id: selectedWebsiteId,
        view: 'drafts',
        date_from: startIso,
        date_to: endIso,
        page: currentPage,
        page_size: 100,
      },
    })
    collected.push(...res.items)
    totalPages = Math.max(1, res.meta.total_pages)
    currentPage += 1
  }
  return collected
}

async function loadWeekData() {
  const version = ++loadVersion
  loading.value = true
  errorMessage.value = ''

  const bounds = weekBounds.value
  const selectedSiteId = websiteFilter.value !== 'all' ? Number(websiteFilter.value) : undefined

  try {
    const [sitesRes, mediumsRes] = await Promise.all([
      request<WebsiteListResponse>('/api/v1/websites', {
        query: { page: 1, page_size: 100 },
      }),
      mediumApi.list(),
    ])
    if (version !== loadVersion) return

    websites.value = sitesRes.items
    mediums.value = mediumsRes.items
    if (!uiStore.websitesCatalog.length && sitesRes.items.length) {
      uiStore.websitesCatalog = sitesRes.items
    }

    const targetSites = sitesRes.items.filter(site =>
      site.status !== 'archived' && (selectedSiteId === undefined || site.id === selectedSiteId),
    )

    const [socialPosts, manualTasksRes, perSiteEditorial] = await Promise.all([
      fetchAllSocialPostsForWeek(bounds.startUtcIso, bounds.endUtcIso, selectedSiteId).catch(() => []),
      mediumApi.manualTasks({ website_id: selectedSiteId }).catch(() => ({ items: [] as ManualPostingTask[] })),
      Promise.all(
        targetSites.map(async (site) => {
          const [topicsRes, articlesRes] = await Promise.allSettled([
            request<{ items: PlannerEditorialTopic[] }>(`/api/v1/editorial/websites/${site.id}/topics`, {
              query: { page: 1, page_size: 100 },
            }),
            request<{ items: PlannerArticleSummary[] }>(`/api/v1/editorial/websites/${site.id}/articles`, {
              query: { page_size: 100 },
            }),
          ])
          return {
            site,
            topics: topicsRes.status === 'fulfilled' ? topicsRes.value.items : [],
            articles: articlesRes.status === 'fulfilled' ? articlesRes.value.items : [],
          }
        }),
      ),
    ])

    if (version !== loadVersion) return

    const builtCards: WeeklyPlannerCard[] = []

    for (const entry of perSiteEditorial) {
      const articleByTopic = new Map<number, PlannerArticleSummary>()
      for (const article of entry.articles) {
        if (!articleByTopic.has(article.topic_id)) {
          articleByTopic.set(article.topic_id, article)
        }
      }
      for (const topic of entry.topics) {
        const card = mapTopicToPlannerCard(topic, entry.site, sitesRes.items, mediumsRes.items, articleByTopic)
        if (card) builtCards.push(card)
      }
    }

    for (const post of socialPosts) {
      const card = mapSocialPostToPlannerCard(post, sitesRes.items, mediumsRes.items)
      if (card) builtCards.push(card)
    }

    for (const task of manualTasksRes.items) {
      const card = mapManualTaskToPlannerCard(task, sitesRes.items, mediumsRes.items)
      if (card) builtCards.push(card)
    }

    allCards.value = builtCards
  }
  catch (error) {
    if (version === loadVersion) {
      errorMessage.value = extractErrorMessage(error, 'Could not load weekly editorial plan.')
    }
  }
  finally {
    if (version === loadVersion) loading.value = false
  }
}

async function generateWeeklyPlan() {
  if (generating.value || loading.value) return
  const bounds = weekBounds.value
  const targetSites = activeWebsites.value.filter(site =>
    site.status === 'active'
    && (websiteFilter.value === 'all' || String(site.id) === websiteFilter.value),
  )

  if (!targetSites.length) {
    toast.add({
      title: 'No active websites available',
      description: 'Add or activate a website before generating a weekly plan.',
      color: 'warning',
    })
    return
  }

  generating.value = true
  try {
    const res = await request<{
      editorial_backlink_created: number
      editorial_random_created: number
      social_backlink_created: number
      social_random_created: number
      manual_backlink_created: number
      manual_random_created: number
      total_created: number
      websites_processed: number
      skipped_reasons: string[]
    }>('/api/v1/editorial/weekly-plans', {
      method: 'POST',
      body: {
        starts_at: bounds.startUtcIso,
        ends_at: bounds.endUtcIso,
        ...(websiteFilter.value !== 'all' ? { website_id: Number(websiteFilter.value) } : {}),
      },
    })

    await loadWeekData()

    const backlinkTotal = res.editorial_backlink_created + res.social_backlink_created + res.manual_backlink_created
    const randomTotal = res.editorial_random_created + res.social_random_created + res.manual_random_created

    if (res.total_created > 0) {
      const skippedHint = res.skipped_reasons.length
        ? ` Note: ${res.skipped_reasons[0]}`
        : ''
      toast.add({
        title: 'Weekly plan generated',
        description: `Created ${res.total_created} item${res.total_created === 1 ? '' : 's'} (${backlinkTotal} backlink, ${randomTotal} random across ${res.websites_processed} active website${res.websites_processed === 1 ? '' : 's'}).${skippedHint}`,
        color: 'success',
      })
    }
    else {
      toast.add({
        title: 'No new items generated',
        description: res.skipped_reasons[0] ?? 'All eligible slots for this week are already planned or limits are set to 0.',
        color: 'warning',
      })
    }
  }
  catch (error) {
    toast.add({
      title: 'Weekly plan generation failed',
      description: extractErrorMessage(error, 'Could not generate weekly plan.'),
      color: 'error',
    })
  }
  finally {
    generating.value = false
  }
}

async function approveWeeklyPlan() {
  const targets = approvableCards.value
  if (!targets.length || approving.value) return

  approving.value = true
  try {
    const results = await Promise.allSettled(
      targets.map(async (card) => {
        if (card.sourceKind === 'editorial_topic') {
          await request(`/api/v1/editorial/websites/${card.websiteId}/topics/${card.sourceId}`, {
            method: 'PATCH',
            body: { status: 'approved' },
          })
        }
        else if (card.sourceKind === 'social_post') {
          await request(`/api/v1/social-posts/${card.sourceId}/approve`, {
            method: 'POST',
          })
        }
      }),
    )

    const approvedCount = results.filter(r => r.status === 'fulfilled').length
    const failedCount = results.length - approvedCount
    await loadWeekData()

    if (approvedCount > 0 && failedCount === 0) {
      toast.add({
        title: 'Weekly plan approved',
        description: `Approved ${approvedCount} planned item${approvedCount === 1 ? '' : 's'}.`,
        color: 'success',
      })
    }
    else if (approvedCount > 0) {
      toast.add({
        title: 'Weekly plan partially approved',
        description: `Approved ${approvedCount} item${approvedCount === 1 ? '' : 's'}; ${failedCount} failed.`,
        color: 'warning',
      })
    }
    else {
      toast.add({
        title: 'Approval failed',
        description: 'None of the selected items could be approved.',
        color: 'error',
      })
    }
  }
  finally {
    approving.value = false
  }
}

async function handleCardClick(card: WeeklyPlannerCard) {
  if (card.sourceKind === 'social_post') {
    uiStore.setWebsiteFilter(card.websiteId)
    await router.push({
      path: '/social-media',
      query: { post_id: String(card.sourceId) },
    })
    return
  }

  if (card.sourceKind === 'manual_task') {
    selectedManualCard.value = card
    manualPublishedUrl.value = card.manualTask?.published_url ?? ''
    manualCancelConfirm.value = false
    manualModalOpen.value = true
    return
  }

  if (card.articleId) {
    uiStore.setWebsiteFilter(card.websiteId)
    await router.push({
      path: '/articles',
      query: { website_id: String(card.websiteId), id: String(card.articleId) },
    })
    return
  }

  selectedTopicCard.value = card
  topicModalOpen.value = true
}

async function openOrCreateArticleForTopic() {
  const card = selectedTopicCard.value
  if (!card || actionBusy.value) return
  actionBusy.value = true
  try {
    const created = await request<{ id: number }>(
      `/api/v1/editorial/websites/${card.websiteId}/topics/${card.sourceId}/article`,
      { method: 'POST' },
    )
    topicModalOpen.value = false
    uiStore.setWebsiteFilter(card.websiteId)
    await router.push({
      path: '/articles',
      query: { website_id: String(card.websiteId), id: String(created.id) },
    })
  }
  catch (error) {
    toast.add({
      title: 'Could not open article editor',
      description: extractErrorMessage(error, 'Please try again.'),
      color: 'error',
    })
  }
  finally {
    actionBusy.value = false
  }
}

async function approveSingleTopic() {
  const card = selectedTopicCard.value
  if (!card || !card.approvable || actionBusy.value) return
  actionBusy.value = true
  try {
    await request(`/api/v1/editorial/websites/${card.websiteId}/topics/${card.sourceId}`, {
      method: 'PATCH',
      body: { status: 'approved' },
    })
    topicModalOpen.value = false
    toast.add({ title: 'Topic approved', color: 'success' })
    await loadWeekData()
  }
  catch (error) {
    toast.add({
      title: 'Topic approval failed',
      description: extractErrorMessage(error, 'Could not approve this topic.'),
      color: 'error',
    })
  }
  finally {
    actionBusy.value = false
  }
}

async function removePlannerCard(card: WeeklyPlannerCard) {
  if (!isCardRemovable(card) || removingCardUid.value === card.uid) return
  removingCardUid.value = card.uid
  actionBusy.value = true
  try {
    if (card.sourceKind === 'editorial_topic') {
      await request(`/api/v1/editorial/websites/${card.websiteId}/topics/${card.sourceId}`, {
        method: 'DELETE',
      })
      toast.add({ title: 'Topic removed', description: `"${card.title}" was removed.`, color: 'success' })
    }
    else if (card.sourceKind === 'social_post') {
      await request(`/api/v1/social-posts/${card.sourceId}/archive`, {
        method: 'POST',
      })
      toast.add({ title: 'Social post removed', description: 'Post removed from weekly plan.', color: 'success' })
    }
    else {
      await request(`/api/v1/mediums/manual-tasks/${card.sourceId}/complete`, {
        method: 'POST',
        body: { completed: false },
      })
      toast.add({ title: 'Manual task removed', description: 'Task cancelled and slot released.', color: 'success' })
    }

    if (selectedTopicCard.value?.uid === card.uid) {
      topicModalOpen.value = false
      selectedTopicCard.value = null
    }
    if (selectedManualCard.value?.uid === card.uid) {
      manualModalOpen.value = false
      selectedManualCard.value = null
    }
    allCards.value = allCards.value.filter(item => item.uid !== card.uid)
    await loadWeekData()
  }
  catch (error) {
    toast.add({
      title: 'Could not remove item',
      description: extractErrorMessage(error, 'Unable to remove this planned item.'),
      color: 'error',
    })
  }
  finally {
    removingCardUid.value = null
    actionBusy.value = false
  }
}

async function removeSelectedTopic() {
  const card = selectedTopicCard.value
  if (!card) return
  await removePlannerCard(card)
}

async function openTopicInKeywordResearch() {
  const card = selectedTopicCard.value
  if (!card) return
  topicModalOpen.value = false
  uiStore.setWebsiteFilter(card.websiteId)
  await router.push('/keyword-research')
}

async function copyText(value: string, label: string) {
  try {
    await navigator.clipboard.writeText(value)
    toast.add({ title: `${label} copied`, color: 'success' })
  }
  catch {
    toast.add({ title: `Could not copy ${label.toLowerCase()}`, color: 'error' })
  }
}

async function submitManualTaskAction() {
  const task = selectedManualCard.value?.manualTask
  if (!task || actionBusy.value) return
  actionBusy.value = true
  try {
    if (manualCancelConfirm.value) {
      await mediumApi.cancelManualTask(task.id)
      toast.add({ title: 'Manual task cancelled', color: 'success' })
    }
    else {
      await mediumApi.completeManualTask(task.id, manualPublishedUrl.value.trim() || null)
      toast.add({ title: 'Manual task marked as completed', color: 'success' })
    }
    manualModalOpen.value = false
    await loadWeekData()
  }
  catch (error) {
    toast.add({
      title: 'Could not update manual task',
      description: extractErrorMessage(error, 'Please try again.'),
      color: 'error',
    })
  }
  finally {
    actionBusy.value = false
  }
}

watch(websiteFilter, () => {
  if (
    mediumFilter.value !== 'all'
    && !availableMediums.value.some(item => String(item.id) === mediumFilter.value)
  ) {
    mediumFilter.value = 'all'
  }
})

watch([weekOffset, websiteFilter], () => {
  void loadWeekData()
})

onMounted(() => {
  void loadWeekData()
})
</script>

<template>
  <div class="space-y-5">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 class="text-2xl font-semibold text-slate-900 dark:text-slate-100">Editorial Planner</h1>
        <p class="mt-1 text-sm text-slate-600 dark:text-slate-400">
          Weekly Monday–Sunday content plan across active websites and mediums ({{ PLANNER_TIMEZONE }}).
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <UButton
          color="primary"
          size="sm"
          :loading="generating"
          :disabled="loading || approving"
          @click="generateWeeklyPlan"
        >
          <Sparkles class="h-4 w-4" />
          Generate Weekly Plan
        </UButton>
        <UButton
          color="success"
          variant="outline"
          size="sm"
          :loading="approving"
          :disabled="!approvableCards.length || loading || generating"
          @click="approveWeeklyPlan"
        >
          <CalendarCheck2 class="h-4 w-4" />
          Approve Weekly Plan{{ approvableCards.length ? ` (${approvableCards.length})` : '' }}
        </UButton>
        <UButton
          color="neutral"
          variant="ghost"
          size="sm"
          aria-label="Refresh weekly plan"
          :disabled="loading || generating || approving"
          @click="loadWeekData"
        >
          <RefreshCw class="h-4 w-4" />
        </UButton>
      </div>
    </div>

    <!-- Week navigation & optional filters -->
    <UCard>
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-2">
          <UButton
            color="neutral"
            variant="outline"
            size="xs"
            aria-label="Previous week"
            :disabled="loading || generating"
            @click="weekOffset -= 1"
          >
            <ChevronLeft class="h-4 w-4" />
            Prev
          </UButton>
          <span class="min-w-44 text-center text-sm font-semibold text-slate-900 dark:text-slate-100">
            {{ weekBounds.dateRangeLabel }}
          </span>
          <UButton
            color="neutral"
            variant="outline"
            size="xs"
            aria-label="Next week"
            :disabled="loading || generating"
            @click="weekOffset += 1"
          >
            Next
            <ChevronRight class="h-4 w-4" />
          </UButton>
          <UButton
            v-if="weekOffset !== 0"
            color="neutral"
            variant="ghost"
            size="xs"
            @click="weekOffset = 0"
          >
            This week
          </UButton>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <USelect
            v-model="websiteFilter"
            :items="websiteOptions"
            size="xs"
            aria-label="Filter by website"
            class="w-40"
          />
          <USelect
            v-model="mediumFilter"
            :items="mediumOptions"
            size="xs"
            aria-label="Filter by medium"
            class="w-44"
          />
          <USelect
            v-model="categoryFilter"
            :items="[
              { label: 'All categories', value: 'all' },
              { label: 'Editorial', value: 'editorial' },
              { label: 'Social', value: 'social' },
              { label: 'Manual', value: 'manual' },
            ]"
            size="xs"
            aria-label="Filter by category"
            class="w-36"
          />
          <USelect
            v-model="contentTypeFilter"
            :items="[
              { label: 'All types', value: 'all' },
              { label: 'Backlink', value: 'backlink' },
              { label: 'Random', value: 'random' },
            ]"
            size="xs"
            aria-label="Filter by content type"
            class="w-32"
          />
          <USelect
            v-model="statusFilter"
            :items="[
              { label: 'All statuses', value: 'all' },
              { label: 'Pending review', value: 'pending_review' },
              { label: 'Approved', value: 'approved' },
              { label: 'Scheduled', value: 'scheduled' },
              { label: 'Published', value: 'published' },
              { label: 'Failed', value: 'failed' },
            ]"
            size="xs"
            aria-label="Filter by status"
            class="w-36"
          />
        </div>
      </div>

      <!-- Weekly status counts -->
      <div class="mt-3 flex flex-wrap items-center gap-2 border-t border-default pt-3 text-xs">
        <span class="inline-flex items-center gap-1.5 rounded-full bg-amber-500/10 px-2.5 py-1 font-medium text-amber-700 dark:text-amber-300">
          Pending Review: <strong>{{ statusCounts.pending_review }}</strong>
        </span>
        <span class="inline-flex items-center gap-1.5 rounded-full bg-sky-500/10 px-2.5 py-1 font-medium text-sky-700 dark:text-sky-300">
          Approved: <strong>{{ statusCounts.approved }}</strong>
        </span>
        <span class="inline-flex items-center gap-1.5 rounded-full bg-indigo-500/10 px-2.5 py-1 font-medium text-indigo-700 dark:text-indigo-300">
          Scheduled: <strong>{{ statusCounts.scheduled }}</strong>
        </span>
        <span class="inline-flex items-center gap-1.5 rounded-full bg-emerald-500/10 px-2.5 py-1 font-medium text-emerald-700 dark:text-emerald-300">
          Published: <strong>{{ statusCounts.published }}</strong>
        </span>
        <span class="inline-flex items-center gap-1.5 rounded-full bg-rose-500/10 px-2.5 py-1 font-medium text-rose-700 dark:text-rose-300">
          Failed: <strong>{{ statusCounts.failed }}</strong>
        </span>
        <button
          v-if="unscheduledCards.length"
          type="button"
          class="ml-auto text-xs font-medium text-primary underline"
          @click="showUnscheduled = !showUnscheduled"
        >
          {{ showUnscheduled ? 'Hide' : 'Show' }} unscheduled ({{ unscheduledCards.length }})
        </button>
      </div>
    </UCard>

    <AppErrorState
      v-if="errorMessage"
      title="Weekly plan unavailable"
      :message="errorMessage"
      retryable
      @retry="loadWeekData"
    />

    <div v-else-if="loading && !allCards.length" class="grid gap-3 md:grid-cols-2 xl:grid-cols-7">
      <USkeleton v-for="col in 7" :key="col" class="h-72 w-full rounded-xl" />
    </div>

    <!-- 7-column Monday to Sunday Calendar -->
    <div v-else class="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-7">
      <section
        v-for="day in groupedCalendar.columns"
        :key="day.dateKey"
        :aria-label="`${day.fullLabel} ${day.displayDate}`"
        class="flex min-h-64 flex-col rounded-xl border border-default bg-default p-2.5"
        :class="day.isToday ? 'ring-1 ring-primary/60' : ''"
      >
        <header class="mb-2.5 flex items-center justify-between border-b border-default pb-2">
          <div class="flex items-baseline gap-1.5">
            <span class="text-sm font-bold text-slate-900 dark:text-slate-100">{{ day.shortLabel }}</span>
            <span class="text-xs text-muted">{{ day.displayDate }}</span>
          </div>
          <UBadge color="neutral" variant="soft" size="xs">{{ day.cards.length }}</UBadge>
        </header>

        <div v-if="!day.cards.length" class="flex flex-1 items-center justify-center py-6 text-center text-xs text-muted">
          No scheduled items
        </div>

        <div v-else class="flex flex-col gap-2">
          <div
            v-for="card in day.cards"
            :key="card.uid"
            role="button"
            tabindex="0"
            class="w-full cursor-pointer rounded-lg border p-2.5 text-left transition focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            :class="CATEGORY_CARD_CLASSES[card.category]"
            @click="handleCardClick(card)"
            @keydown.enter.prevent="handleCardClick(card)"
            @keydown.space.prevent="handleCardClick(card)"
          >
            <div class="flex items-start justify-between gap-1">
              <div class="flex flex-wrap items-center gap-1">
                <UBadge :color="CATEGORY_BADGE_COLORS[card.category]" variant="soft" size="xs">
                  {{ card.categoryLabel }}
                </UBadge>
                <UBadge :color="STATUS_BADGE_COLORS[card.statusBucket]" variant="subtle" size="xs" class="capitalize">
                  {{ card.statusLabel }}
                </UBadge>
              </div>
              <button
                v-if="isCardRemovable(card)"
                type="button"
                class="-mr-1 -mt-1 inline-flex shrink-0 items-center justify-center rounded p-1 text-slate-400 transition hover:bg-rose-100 hover:text-rose-600 focus:outline-none focus-visible:ring-2 focus-visible:ring-rose-500 dark:hover:bg-rose-950/60 dark:hover:text-rose-400"
                :disabled="removingCardUid === card.uid"
                title="Remove from weekly plan"
                aria-label="Remove item"
                @click.stop="removePlannerCard(card)"
              >
                <Trash2 class="h-3.5 w-3.5" />
              </button>
            </div>

            <p class="mt-1.5 truncate text-xs font-semibold text-slate-900 dark:text-slate-100">
              {{ card.accountName }}
            </p>
            <p class="truncate text-[11px] text-slate-600 dark:text-slate-400">
              {{ card.platformName }}
            </p>

            <p class="mt-1.5 text-xs font-medium text-slate-800 dark:text-slate-200">
              <template v-if="card.contentType === 'backlink'">
                Backlink — {{ card.targetWebsiteName || card.websiteName }}
              </template>
              <template v-else>
                Random
              </template>
            </p>

            <p v-if="card.contentType === 'backlink' && card.backlinkTier" class="mt-0.5 text-[11px] font-medium text-slate-700 dark:text-slate-300">
              {{ card.backlinkTier }}
            </p>

            <p class="mt-1 line-clamp-2 text-[11px] text-slate-600 dark:text-slate-400">
              {{ card.title }}
            </p>

            <div class="mt-2 flex items-center justify-between border-t border-black/5 pt-1.5 text-[11px] text-slate-600 dark:border-white/10 dark:text-slate-400">
              <span>{{ card.timeLabel }}</span>
              <span class="truncate pl-2">{{ card.websiteName }}</span>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- Optional unscheduled backlog tray -->
    <UCard v-if="showUnscheduled && unscheduledCards.length">
      <template #header>
        <div class="flex items-center justify-between gap-2">
          <h2 class="text-sm font-semibold">Unscheduled planned items ({{ unscheduledCards.length }})</h2>
          <span class="text-xs text-muted">Items without a scheduled date/time</span>
        </div>
      </template>
      <div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        <div
          v-for="card in unscheduledCards"
          :key="card.uid"
          role="button"
          tabindex="0"
          class="cursor-pointer rounded-lg border p-2.5 text-left transition focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          :class="CATEGORY_CARD_CLASSES[card.category]"
          @click="handleCardClick(card)"
          @keydown.enter.prevent="handleCardClick(card)"
          @keydown.space.prevent="handleCardClick(card)"
        >
          <div class="flex items-start justify-between gap-1">
            <div class="flex flex-wrap items-center gap-1">
              <UBadge :color="CATEGORY_BADGE_COLORS[card.category]" variant="soft" size="xs">{{ card.categoryLabel }}</UBadge>
              <UBadge :color="STATUS_BADGE_COLORS[card.statusBucket]" variant="subtle" size="xs" class="capitalize">{{ card.statusLabel }}</UBadge>
            </div>
            <button
              v-if="isCardRemovable(card)"
              type="button"
              class="-mr-1 -mt-1 inline-flex shrink-0 items-center justify-center rounded p-1 text-slate-400 transition hover:bg-rose-100 hover:text-rose-600 focus:outline-none focus-visible:ring-2 focus-visible:ring-rose-500 dark:hover:bg-rose-950/60 dark:hover:text-rose-400"
              :disabled="removingCardUid === card.uid"
              title="Remove from weekly plan"
              aria-label="Remove item"
              @click.stop="removePlannerCard(card)"
            >
              <Trash2 class="h-3.5 w-3.5" />
            </button>
          </div>
          <p class="mt-1.5 truncate text-xs font-semibold">{{ card.accountName }} · {{ card.platformName }}</p>
          <p class="mt-1 text-xs font-medium">
            <template v-if="card.contentType === 'backlink'">Backlink — {{ card.targetWebsiteName || card.websiteName }}</template>
            <template v-else>Random</template>
          </p>
          <p class="mt-1 line-clamp-1 text-[11px] text-muted">{{ card.title }}</p>
        </div>
      </div>
    </UCard>

    <!-- Editorial topic modal (when topic does not yet have an article draft) -->
    <UModal
      v-model:open="topicModalOpen"
      :title="selectedTopicCard ? selectedTopicCard.title : 'Editorial topic'"
      :ui="{ content: 'sm:max-w-lg' }"
    >
      <template #body>
        <div v-if="selectedTopicCard" class="space-y-4 text-sm">
          <div class="flex flex-wrap items-center gap-2">
            <UBadge color="info" variant="soft">Editorial</UBadge>
            <UBadge :color="STATUS_BADGE_COLORS[selectedTopicCard.statusBucket]" variant="subtle" class="capitalize">
              {{ selectedTopicCard.statusLabel }}
            </UBadge>
            <span class="text-xs text-muted">{{ selectedTopicCard.websiteName }}</span>
          </div>

          <dl class="grid grid-cols-2 gap-3 rounded-lg border border-default p-3 text-xs">
            <div>
              <dt class="text-muted">Medium</dt>
              <dd class="mt-0.5 font-medium">{{ selectedTopicCard.accountName }} · {{ selectedTopicCard.platformName }}</dd>
            </div>
            <div>
              <dt class="text-muted">Scheduled</dt>
              <dd class="mt-0.5 font-medium">{{ selectedTopicCard.scheduledAtIso ? formatDateTime(selectedTopicCard.scheduledAtIso) : 'Unscheduled' }}</dd>
            </div>
            <div>
              <dt class="text-muted">Content Type</dt>
              <dd class="mt-0.5 font-medium">
                {{ selectedTopicCard.contentTypeLabel }}
                <template v-if="selectedTopicCard.targetWebsiteName"> — {{ selectedTopicCard.targetWebsiteName }}</template>
              </dd>
            </div>
            <div v-if="selectedTopicCard.topic?.focus_keyphrase">
              <dt class="text-muted">Focus Keyphrase</dt>
              <dd class="mt-0.5 font-medium">{{ selectedTopicCard.topic.focus_keyphrase }}</dd>
            </div>
          </dl>

          <a
            v-if="publicHttpLink(selectedTopicCard.targetUrl)"
            :href="publicHttpLink(selectedTopicCard.targetUrl)!"
            target="_blank"
            rel="noopener noreferrer"
            class="inline-flex items-center gap-1 break-all text-xs text-primary underline"
          >
            {{ selectedTopicCard.targetUrl }}
            <ExternalLink class="h-3 w-3 shrink-0" />
          </a>

          <div class="flex flex-wrap gap-2 pt-2">
            <UButton color="primary" size="sm" :loading="actionBusy" @click="openOrCreateArticleForTopic">
              Open Article Editor
            </UButton>
            <UButton
              v-if="selectedTopicCard.approvable"
              color="success"
              variant="outline"
              size="sm"
              :loading="actionBusy"
              @click="approveSingleTopic"
            >
              <Check class="h-4 w-4" />
              Approve Topic
            </UButton>
            <UButton color="neutral" variant="outline" size="sm" :disabled="actionBusy" @click="openTopicInKeywordResearch">
              Open in Keyword Research
            </UButton>
            <UButton
              v-if="isCardRemovable(selectedTopicCard)"
              color="error"
              variant="outline"
              size="sm"
              :loading="actionBusy"
              @click="removeSelectedTopic"
            >
              <Trash2 class="h-4 w-4" />
              Remove Topic
            </UButton>
          </div>
        </div>
      </template>
    </UModal>

    <!-- Manual posting task modal -->
    <UModal
      v-model:open="manualModalOpen"
      :title="selectedManualCard ? `${selectedManualCard.accountName} · Manual Task` : 'Manual Posting Task'"
      :ui="{ content: 'sm:max-w-xl' }"
    >
      <template #body>
        <div v-if="selectedManualCard?.manualTask" class="space-y-4 text-sm">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p class="font-medium">
                {{ selectedManualCard.websiteName }} · {{ mediumPostTypes[selectedManualCard.manualTask.post_type] }}
              </p>
              <p class="text-xs text-muted">
                {{ formatDateTime(selectedManualCard.manualTask.scheduled_at) }} ({{ PLANNER_TIMEZONE }})
              </p>
            </div>
            <UBadge :color="STATUS_BADGE_COLORS[selectedManualCard.statusBucket]" variant="subtle" class="capitalize">
              {{ selectedManualCard.statusLabel }}
            </UBadge>
          </div>

          <div class="space-y-1">
            <p class="text-xs font-medium text-muted">Prepared content</p>
            <p class="whitespace-pre-wrap break-words rounded-md border border-default p-3 text-sm">
              {{ selectedManualCard.manualTask.caption }}
            </p>
          </div>

          <p v-if="selectedManualCard.manualTask.instructions" class="whitespace-pre-wrap text-xs text-muted">
            {{ selectedManualCard.manualTask.instructions }}
          </p>

          <a
            v-if="publicHttpLink(selectedManualCard.manualTask.target_url)"
            :href="publicHttpLink(selectedManualCard.manualTask.target_url)!"
            target="_blank"
            rel="noopener noreferrer"
            class="block break-all text-xs text-primary underline"
          >
            {{ selectedManualCard.manualTask.target_url }}
          </a>

          <div class="flex flex-wrap gap-2">
            <UButton
              size="xs"
              color="neutral"
              variant="outline"
              @click="copyText(selectedManualCard.manualTask.caption, 'Content')"
            >
              <Copy class="h-3.5 w-3.5" />
              Copy Content
            </UButton>
            <UButton
              v-if="selectedManualCard.manualTask.target_url"
              size="xs"
              color="neutral"
              variant="outline"
              @click="copyText(selectedManualCard.manualTask.target_url, 'Link')"
            >
              Copy Link
            </UButton>
            <UButton
              v-if="publicHttpLink(selectedManualCard.manualTask.profile_url)"
              :to="publicHttpLink(selectedManualCard.manualTask.profile_url)!"
              target="_blank"
              rel="noopener noreferrer"
              size="xs"
              color="neutral"
              variant="outline"
            >
              Open Profile
            </UButton>
          </div>

          <form
            v-if="selectedManualCard.manualTask.status === 'pending'"
            class="space-y-3 rounded-lg border border-default p-3"
            @submit.prevent="submitManualTaskAction"
          >
            <label v-if="!manualCancelConfirm" class="block space-y-1 text-xs">
              <span class="font-medium">Published URL (optional)</span>
              <UInput v-model="manualPublishedUrl" type="url" placeholder="https://..." class="block" />
            </label>
            <p v-else class="text-xs text-rose-600 dark:text-rose-400">
              Cancel this manual posting task and release its scheduled slot?
            </p>
            <div class="flex flex-wrap gap-2">
              <UButton
                type="submit"
                size="sm"
                :color="manualCancelConfirm ? 'error' : 'primary'"
                :loading="actionBusy"
              >
                {{ manualCancelConfirm ? 'Confirm Cancellation' : 'Mark as Completed' }}
              </UButton>
              <UButton
                type="button"
                size="sm"
                color="neutral"
                variant="outline"
                :disabled="actionBusy"
                @click="manualCancelConfirm = !manualCancelConfirm"
              >
                {{ manualCancelConfirm ? 'Back to Complete' : 'Cancel Task' }}
              </UButton>
            </div>
          </form>
        </div>
      </template>
    </UModal>
  </div>
</template>
