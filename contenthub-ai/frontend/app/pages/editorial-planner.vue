<script setup lang="ts">
import {
  CalendarCheck2,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  GripVertical,
  RefreshCw,
  Sparkles,
  Trash2,
} from 'lucide-vue-next'
import type { MediaAsset, SocialPostItem, SocialPostListResponse, Website, WebsiteListResponse } from '~/types/api'
import type { ManualPostingTask, Medium, MediumCategory } from '~/types/mediums'
import { extractErrorMessage, formatDateTime } from '~/utils/format'
import { articleRouteForScope } from '~/utils/articleScope'
import { publicHttpLink } from '~/utils/mediums'
import {
  groupCardsByDay,
  isCardClearable,
  isCardMovable,
  isCardRemovable,
  mapManualTaskToPlannerCard,
  mapSocialPostToPlannerCard,
  mapTopicToPlannerCard,
  moveCardToDateInList,
  PLANNER_TIMEZONE,
  socialApprovalResult,
  summarizeCardCounts,
  getWeekBounds,
  type PlannerArticleSummary,
  type PlannerContentType,
  type PlannerEditorialTopic,
  type PlannerStatusBucket,
  type WeeklyPlannerCard,
  type WeeklySlot,
  weeklyGenerationCounts,
  slotCard,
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
const clearing = ref(false)
const clearConfirmOpen = ref(false)
const actionBusy = ref(false)
const removingCardUid = ref<string | null>(null)
const draggingCardUid = ref<string | null>(null)
const dragOverDateKey = ref<string | null>(null)
const reschedulingCardUid = ref<string | null>(null)
const topicRescheduleDate = ref('')
const errorMessage = ref('')
let wasDraggingRecently = false

const websites = ref<Website[]>([])
const mediums = ref<Medium[]>([])
const allCards = ref<WeeklyPlannerCard[]>([])

const selectedTopicCard = ref<WeeklyPlannerCard | null>(null)
const topicModalOpen = ref(false)
const socialModalOpen = ref(false)
const socialSelection = ref<{ slotId?: number, postId?: number } | null>(null)
const socialLoadError = ref('')
const selectedManualCard = ref<WeeklyPlannerCard | null>(null)
const manualModalOpen = ref(false)
const manualPublishedUrl = ref('')
const manualCancelConfirm = ref(false)

let loadVersion = 0
interface Progress { items: WeeklySlot[], editorial_status: string | null }
const progress = ref<Progress>({ items: [], editorial_status: null })
const retrying = ref<number | null>(null)
const activeJobStates = ['scheduled', 'pending', 'queued', 'generating', 'running', 'deferred']
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false

function getProgress() {
  return request<Progress>('/api/v1/editorial/weekly-plans/progress', {
    query: {
      starts_at: weekBounds.value.startUtcIso, ends_at: weekBounds.value.endUtcIso,
      website_id: Number(websiteFilter.value) || undefined,
    },
  })
}

function followProgress(version: number) {
  clearTimeout(timer)
  if (disposed || (!progress.value.items.some(s => activeJobStates.includes(s.status))
    && !activeJobStates.includes(progress.value.editorial_status ?? ''))) return
  timer = setTimeout(async () => {
    if (version !== loadVersion || disposed) return
    try {
      const next = await getProgress()
      if (version !== loadVersion || disposed) return
      if (next.editorial_status !== progress.value.editorial_status
        || weeklyGenerationCounts(next.items).generated !== weeklyGenerationCounts(progress.value.items).generated) {
        await loadWeekData(true)
        return
      }
      progress.value = next
    }
    catch {
      // Retain the previous snapshot across a temporary disconnection.
    }
    if (version === loadVersion) followProgress(version)
  }, 7000)
}

async function retrySlot(id: number) {
  if (retrying.value !== null) return
  retrying.value = id
  try {
    await request(`/api/v1/editorial/weekly-plans/slots/${id}/retry`, { method: 'POST' })
    await loadWeekData(true)
  }
  catch (error) {
    toast.add({ title: extractErrorMessage(error, 'Could not retry this post.'), color: 'error' })
  }
  finally { retrying.value = null }
}

const weekBounds = computed(() => getWeekBounds(undefined, weekOffset.value))

const activeWebsites = computed(() =>
  websites.value.filter(site => site.status !== 'archived'),
)

const websiteOptions = computed(() => [
  { label: 'All websites', value: 'all' },
  { label: 'All random posts', value: 'random' },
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

const weeklySlots = computed(() => progress.value.items.filter(s =>
  (mediumFilter.value === 'all' || String(s.medium_id) === mediumFilter.value)
  && (websiteFilter.value !== 'random' || s.content_type === 'random_post')
  && (contentTypeFilter.value === 'all' || s.content_type === `${contentTypeFilter.value}_post`),
))
const generation = computed(() => weeklyGenerationCounts(weeklySlots.value))
const pendingCards = computed(() => {
  const ids = new Set(allCards.value.filter(c => c.sourceKind === 'social_post').map(c => c.sourceId))
  return weeklySlots.value.filter(s => !s.social_post_id || !ids.has(s.social_post_id))
    .map(s => slotCard(s, websites.value, mediums.value))
})

// Keep the same dialog open when the worker replaces a proposal with a draft.
const selectedSocialCard = computed(() => {
  const selection = socialSelection.value
  if (!selection) return null
  const slot = progress.value.items.find(s => s.id === selection.slotId)
  const postId = slot?.social_post_id ?? selection.postId
  const post = allCards.value.find(c => c.sourceKind === 'social_post' && c.sourceId === postId)
  return post ?? (slot ? slotCard(slot, websites.value, mediums.value) : null)
})

watch(() => selectedSocialCard.value?.slot?.social_post_id, async (postId, _, onCleanup) => {
  // The week list may have loaded just before the worker saved the draft.
  if (!postId) return
  let cancelled = false
  onCleanup(() => { cancelled = true })
  try {
    const post = await request<SocialPostItem>(`/api/v1/social-posts/${postId}`)
    const card = mapSocialPostToPlannerCard(post, websites.value, mediums.value)
    if (!cancelled && card && !allCards.value.some(c => c.uid === card.uid)) {
      card.approvedForGeneration = selectedSocialCard.value?.slot?.approved_for_generation
      allCards.value.push(card)
    }
  }
  catch (error) {
    if (!cancelled) socialLoadError.value = extractErrorMessage(error, 'Could not load the post.')
  }
})

watch(socialModalOpen, (open) => {
  if (!open) {
    socialSelection.value = null
    socialLoadError.value = ''
  }
})
const baseFilteredCards = computed(() =>
  [...allCards.value, ...pendingCards.value].filter((card) => {
    if (websiteFilter.value === 'random') {
      if (card.contentType !== 'random') return false
    }
    else if (websiteFilter.value !== 'all') {
      if (String(card.websiteId) !== websiteFilter.value) return false
    }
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

const clearableWeekCards = computed(() =>
  baseFilteredCards.value.filter(card =>
    isCardClearable(card) && (card.dateKey === null || weekDateKeys.value.has(card.dateKey)),
  ),
)

const hasClearScopeFilter = computed(() =>
  websiteFilter.value !== 'all'
  || mediumFilter.value !== 'all'
  || categoryFilter.value !== 'all'
  || contentTypeFilter.value !== 'all',
)

const clearConfirmDescription = computed(() => {
  const scopeNote = hasClearScopeFilter.value
    ? 'matching your active website, medium, category, or content type filters '
    : ''
  return `Clear the weekly plan ${scopeNote}for ${weekBounds.value.dateRangeLabel}? Approved topics and their drafts, approved social posts and published items will stay. Other unpublished items will be removed and their scheduled jobs cancelled.`
})

async function fetchAllSocialPostsForWeek(
  startIso: string,
  endIso: string,
  selectedWebsiteId?: number,
): Promise<SocialPostListResponse['items']> {
  const collected: SocialPostListResponse['items'] = []
  let currentPage = 1
  let totalPages = 1

  while (currentPage <= totalPages) {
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

async function loadWeekData(quiet: boolean | Event = false) {
  const version = ++loadVersion
  clearTimeout(timer)
  loading.value = quiet !== true
  errorMessage.value = ''

  const bounds = weekBounds.value
  const selectedSiteId = websiteFilter.value !== 'all' && websiteFilter.value !== 'random'
    ? Number(websiteFilter.value)
    : undefined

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

    const [current, socialPosts, manualTasksRes, perSiteEditorial] = await Promise.all([
      getProgress(),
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

    const approvedSocialIds = new Set(current.items.filter(slot => slot.approved_for_generation).map(slot => slot.social_post_id))
    for (const post of socialPosts) {
      const card = mapSocialPostToPlannerCard(post, sitesRes.items, mediumsRes.items)
      if (card) builtCards.push({ ...card, approvedForGeneration: approvedSocialIds.has(post.id) })
    }

    for (const task of manualTasksRes.items) {
      const card = mapManualTaskToPlannerCard(task, sitesRes.items, mediumsRes.items)
      if (card) builtCards.push(card)
    }

    allCards.value = builtCards
    progress.value = current
    followProgress(version)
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
  const isSpecificWebsite = websiteFilter.value !== 'all' && websiteFilter.value !== 'random'
  const targetSites = activeWebsites.value.filter(site =>
    site.status === 'active'
    && (!isSpecificWebsite || String(site.id) === websiteFilter.value),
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
      job_ids: number[]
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
        ...(isSpecificWebsite ? { website_id: Number(websiteFilter.value) } : {}),
      },
    })

    await loadWeekData()

    const backlinkTotal = res.editorial_backlink_created + res.social_backlink_created + res.manual_backlink_created
    const randomTotal = res.editorial_random_created + res.social_random_created + res.manual_random_created

    if (res.job_ids.length > 0) {
      const skippedHint = res.skipped_reasons.length
        ? ` Note: ${res.skipped_reasons[0]}`
        : ''
      toast.add({
        title: `Preparing the weekly plan · ${res.job_ids.length} jobs`,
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

function approveSocialTopics(cards: WeeklyPlannerCard[]) {
  return request<{ approved: number, job_ids: number[] }>('/api/v1/editorial/weekly-plans/slots/approve', {
    method: 'POST',
    body: { slots: cards.map(({ slot }) => ({ slot_id: slot!.id, job_id: slot!.job_id })) },
  })
}

const generatingSocialImage = ref(false)

async function generateSocialPostImage(postId: number) {
  const card = selectedSocialCard.value
  const post = card?.socialPost
  if (!post || post.id !== postId || generatingSocialImage.value) return
  const prompt = [post.title?.trim(), post.caption?.trim()]
    .filter(Boolean)
    .join('\n')
    .slice(0, 1500)
  if (prompt.length < 5) {
    toast.add({
      title: 'Cannot generate image',
      description: 'This social post needs a title or caption first.',
      color: 'warning',
    })
    return
  }
  generatingSocialImage.value = true
  try {
    const asset = await request<MediaAsset>(
      `/api/v1/social-posts/${post.id}/generate-image`,
      { method: 'POST', body: { prompt } },
    )
    const updated = await request<SocialPostItem>(
      `/api/v1/social-posts/${post.id}`,
      { method: 'PATCH', body: { featured_media_id: asset.id } },
    )
    const mapped = mapSocialPostToPlannerCard(updated, websites.value, mediums.value)
    if (mapped) {
      mapped.approvedForGeneration = card.approvedForGeneration
      const idx = allCards.value.findIndex(item => item.uid === mapped.uid)
      if (idx >= 0) allCards.value.splice(idx, 1, mapped)
      else allCards.value.push(mapped)
    }
    toast.add({
      title: 'Image generated',
      description: 'Attached the generated image to this social post.',
      color: 'success',
    })
    await loadWeekData(true)
  }
  catch (error) {
    toast.add({
      title: 'Image generation failed',
      description: extractErrorMessage(error, 'Could not generate an image for this social post.'),
      color: 'error',
    })
  }
  finally {
    generatingSocialImage.value = false
  }
}

async function approveSocialCard() {
  const card = selectedSocialCard.value
  if (!card?.approvable || actionBusy.value || approving.value) return
  actionBusy.value = true
  try {
    if (card.slot) {
      await approveSocialTopics([card])
      toast.add({ title: 'Topic approved', description: 'Your post is queued for generation.', color: 'success' })
    }
    else if (card.socialPost) {
      const approved = await request<SocialPostItem>(`/api/v1/social-posts/${card.sourceId}/approve`, { method: 'POST' })
      toast.add({
        title: socialApprovalResult(approved),
        description: approved.scheduled_for ? formatDateTime(approved.scheduled_for, PLANNER_TIMEZONE) : undefined,
        color: 'success',
      })
    }
    await loadWeekData(true)
  }
  catch (error) {
    toast.add({ title: 'Approval failed', description: extractErrorMessage(error, 'Review this social post and try again.'), color: 'error' })
    await loadWeekData(true)
  }
  finally { actionBusy.value = false }
}

async function approveWeeklyPlan() {
  const targets = approvableCards.value
  if (!targets.length || approving.value) return

  approving.value = true
  try {
    const socialTopics = targets.filter(card => card.slot)
    const queued = socialTopics.length ? approveSocialTopics(socialTopics) : null
    const results = await Promise.allSettled(
      targets.map(async (card) => {
        if (card.slot) {
          await queued
        }
        else if (card.sourceKind === 'editorial_topic') {
          await request(`/api/v1/editorial/websites/${card.websiteId}/topics/${card.sourceId}`, {
            method: 'PATCH',
            body: { status: 'approved' },
          })
        }
        else if (card.sourceKind === 'social_post') {
          return await request<SocialPostItem>(`/api/v1/social-posts/${card.sourceId}/approve`, {
            method: 'POST',
          })
        }
      }),
    )

    const approvedCount = results.filter(r => r.status === 'fulfilled').length
    const failedCount = results.length - approvedCount
    const approvedBlogTopics = targets.filter((card, index) =>
      results[index]?.status === 'fulfilled'
      && card.sourceKind === 'editorial_topic'
      && card.mediumId === null,
    ).length
    const queuedSocial = targets.filter((card, i) => card.slot && results[i]?.status === 'fulfilled').length
    const scheduledPosts = results.filter(result =>
      result.status === 'fulfilled' && result.value?.publishing_status === 'scheduled',
    ).length
    const generationMessage = [
      scheduledPosts ? ` Scheduled ${scheduledPosts} reviewed social post${scheduledPosts === 1 ? '' : 's'}.` : '',
      approvedBlogTopics ? ` Article generation started for ${approvedBlogTopics} Blog Planner topic${approvedBlogTopics === 1 ? '' : 's'}.` : '',
      queuedSocial ? ` Queued ${queuedSocial} social post${queuedSocial === 1 ? '' : 's'} for generation.` : '',
    ].join('')
    await loadWeekData()

    if (approvedCount > 0 && failedCount === 0) {
      toast.add({
        title: 'Weekly plan approved',
        description: `Approved ${approvedCount} planned item${approvedCount === 1 ? '' : 's'}.${generationMessage}`,
        color: 'success',
      })
    }
    else if (approvedCount > 0) {
      toast.add({
        title: 'Weekly plan partially approved',
        description: `Approved ${approvedCount} item${approvedCount === 1 ? '' : 's'}; ${failedCount} failed.${generationMessage}`,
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

interface WeeklyPlanClearResult {
  starts_at: string
  ends_at: string
  editorial_deleted: number
  social_removed: number
  manual_removed: number
  total_cleared: number
  skipped_published: number
}

function openClearConfirm() {
  if (!clearableWeekCards.value.length || loading.value || generating.value || approving.value || clearing.value) return
  clearConfirmOpen.value = true
}

async function clearWeeklyPlan() {
  if (clearing.value) return
  clearing.value = true
  try {
    const isSpecificWebsite = websiteFilter.value !== 'all' && websiteFilter.value !== 'random'
    const resolvedContentType = websiteFilter.value === 'random'
      ? (contentTypeFilter.value !== 'all' ? contentTypeFilter.value : 'random')
      : isSpecificWebsite
        ? (contentTypeFilter.value !== 'all' ? contentTypeFilter.value : 'backlink')
        : (contentTypeFilter.value !== 'all' ? contentTypeFilter.value : undefined)

    const res = await request<WeeklyPlanClearResult>('/api/v1/editorial/weekly-plans/clear', {
      method: 'POST',
      body: {
        starts_at: weekBounds.value.startUtcIso,
        ends_at: weekBounds.value.endUtcIso,
        website_id: isSpecificWebsite ? Number(websiteFilter.value) : undefined,
        medium_id: mediumFilter.value !== 'all' ? Number(mediumFilter.value) : undefined,
        category: categoryFilter.value !== 'all' ? categoryFilter.value : undefined,
        content_type: resolvedContentType,
      },
    })
    clearConfirmOpen.value = false
    await loadWeekData()

    const preservedNote = res.skipped_published > 0
      ? ` Kept ${res.skipped_published} published item${res.skipped_published === 1 ? '' : 's'}.`
      : ''

    if (res.total_cleared > 0) {
      toast.add({
        title: 'Weekly plan cleared',
        description: `Removed ${res.total_cleared} planned item${res.total_cleared === 1 ? '' : 's'} (${res.editorial_deleted} editorial, ${res.social_removed} social, ${res.manual_removed} manual).${preservedNote}`,
        color: 'success',
      })
    }
    else {
      toast.add({
        title: 'No planned items cleared',
        description: `No removable items matched the selected week filters.${preservedNote}`,
        color: 'neutral',
      })
    }
  }
  catch (error) {
    toast.add({
      title: 'Failed to clear weekly plan',
      description: extractErrorMessage(error, 'Could not clear the weekly plan.'),
      color: 'error',
    })
  }
  finally {
    clearing.value = false
  }
}

async function handleCardClick(card: WeeklyPlannerCard) {
  if (wasDraggingRecently || draggingCardUid.value) return
  if (card.sourceKind === 'social_post') {
    socialSelection.value = card.slot ? { slotId: card.slot.id } : { postId: card.sourceId }
    socialModalOpen.value = true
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
      path: articleRouteForScope(card.mediumId ? 'medium' : 'website'),
      query: { website_id: String(card.websiteId), id: String(card.articleId) },
    })
    return
  }

  selectedTopicCard.value = card
  topicRescheduleDate.value = card.dateKey ?? weekBounds.value.days[0]?.dateKey ?? ''
  topicModalOpen.value = true
}

function onCardDragStart(event: DragEvent, card: WeeklyPlannerCard) {
  if (!isCardMovable(card) || reschedulingCardUid.value === card.uid) {
    event.preventDefault()
    return
  }
  draggingCardUid.value = card.uid
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', card.uid)
  }
}

function onCardDragEnd() {
  draggingCardUid.value = null
  dragOverDateKey.value = null
  wasDraggingRecently = true
  setTimeout(() => {
    wasDraggingRecently = false
  }, 150)
}

function onDayDragOver(event: DragEvent, dateKey: string) {
  if (!draggingCardUid.value) return
  event.preventDefault()
  if (event.dataTransfer) {
    event.dataTransfer.dropEffect = 'move'
  }
  dragOverDateKey.value = dateKey
}

function onDayDragLeave(event: DragEvent, dateKey: string) {
  const current = event.currentTarget as HTMLElement | null
  const related = event.relatedTarget as Node | null
  if (current && related && current.contains(related)) return
  if (dragOverDateKey.value === dateKey) {
    dragOverDateKey.value = null
  }
}

async function rescheduleCardToDate(card: WeeklyPlannerCard, targetDateKey: string) {
  if (!isCardMovable(card) || reschedulingCardUid.value === card.uid) return false
  const recheck = card.dateKey === targetDateKey
  if (recheck && card.rawStatus !== 'awaiting_source_update') return false

  const previousCards = allCards.value
  allCards.value = moveCardToDateInList(allCards.value, card.uid, targetDateKey)
  reschedulingCardUid.value = card.uid
  try {
    const res = await request<{
      source_kind: WeeklyPlannerCard['sourceKind']
      source_id: number
      scheduled_at: string
      display_timezone: string
    }>('/api/v1/editorial/weekly-plans/reschedule', {
      method: 'POST',
      body: {
        source_kind: card.sourceKind,
        source_id: card.sourceId,
        ...(recheck && card.scheduledAtIso ? { target_publish_at: card.scheduledAtIso } : { target_date: targetDateKey }),
        display_timezone: PLANNER_TIMEZONE,
      },
    })
    allCards.value = moveCardToDateInList(
      allCards.value,
      card.uid,
      targetDateKey,
      res.scheduled_at,
    )
    await loadWeekData()
    const waiting = allCards.value.find(item => item.uid === card.uid)?.rawStatus === 'awaiting_source_update'
    toast.add({
      title: recheck ? 'Match eligibility checked' : 'Posting date updated',
      description: waiting
        ? 'Awaiting Source Update. Refresh the match schedule in Content Sources.'
        : `Posting date ${formatDateTime(res.scheduled_at, PLANNER_TIMEZONE)}`,
      color: waiting ? 'warning' : 'success',
    })
    return true
  }
  catch (error) {
    allCards.value = previousCards
    toast.add({
      title: recheck ? 'Could not recheck the match' : 'Could not move post',
      description: extractErrorMessage(error, 'This post could not be moved to that date.'),
      color: 'error',
    })
    return false
  }
  finally {
    reschedulingCardUid.value = null
  }
}

async function onDayDrop(event: DragEvent, targetDateKey: string) {
  event.preventDefault()
  const droppedUid = draggingCardUid.value || event.dataTransfer?.getData('text/plain') || ''
  draggingCardUid.value = null
  dragOverDateKey.value = null
  if (!droppedUid) return
  const card = allCards.value.find(item => item.uid === droppedUid)
  if (!card) return
  await rescheduleCardToDate(card, targetDateKey)
}

async function saveTopicModalReschedule() {
  const card = selectedTopicCard.value
  if (!card || !topicRescheduleDate.value) return
  const moved = await rescheduleCardToDate(card, topicRescheduleDate.value)
  if (moved) {
    topicModalOpen.value = false
  }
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
      path: articleRouteForScope(card.mediumId ? 'medium' : 'website'),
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
    toast.add({
      title: 'Topic approved',
      description: card.mediumId === null
        ? 'Article generation started. The draft will include up to two images.'
        : undefined,
      color: 'success',
    })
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
  socialModalOpen.value = false
  void loadWeekData()
})

onMounted(() => {
  void loadWeekData()
})
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <div class="space-y-5">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 class="text-2xl font-semibold text-slate-900 dark:text-slate-100">Editorial Planner</h1>
        <p class="mt-1 text-sm text-slate-600 dark:text-slate-400">
          Weekly Monday–Sunday content plan across active websites and mediums ({{ PLANNER_TIMEZONE }}). Drag any planned post onto another day to change its posting date.
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <UButton
          color="primary"
          size="sm"
          :loading="generating"
          :disabled="loading || approving || clearing"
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
          :disabled="!approvableCards.length || loading || generating || clearing || actionBusy"
          @click="approveWeeklyPlan"
        >
          <CalendarCheck2 class="h-4 w-4" />
          Approve Weekly Plan{{ approvableCards.length ? ` (${approvableCards.length})` : '' }}
        </UButton>
        <UButton
          color="error"
          variant="outline"
          size="sm"
          :loading="clearing"
          :disabled="!clearableWeekCards.length || loading || generating || approving || clearing"
          @click="openClearConfirm"
        >
          <Trash2 class="h-4 w-4" />
          Clear Plan
        </UButton>
        <UButton
          color="neutral"
          variant="ghost"
          size="sm"
          aria-label="Refresh weekly plan"
          :disabled="loading || generating || approving || clearing"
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

      <div v-if="generation.planned && ['all', 'social'].includes(categoryFilter)" class="mt-3 border-t border-default pt-3 text-xs" aria-live="polite">
        <div class="flex flex-wrap items-center gap-x-4 gap-y-1">
          <strong>Social posts</strong>
          <span v-for="(value, label) in generation" :key="label" class="capitalize">
            {{ label === 'awaitingApproval' ? 'Awaiting approval' : label }} <strong class="tabular-nums">{{ value }}</strong>
          </span>
          <NuxtLink to="/automation" class="ml-auto text-primary underline">View queue</NuxtLink>
        </div>
        <progress class="mt-2 h-1.5 w-full accent-emerald-600" :max="generation.planned" :value="generation.generated" aria-label="Generated social posts" />
        <p class="mt-1 text-muted">Approve a topic to generate a draft. Approving a finished post schedules it for the planned time. Overdue posts can publish immediately.</p>
      </div>
      <p v-if="progress.editorial_status" class="mt-2 text-xs text-muted">
        Editorial preparation · {{ progress.editorial_status }}
      </p>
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
        class="flex min-h-64 flex-col rounded-xl border border-default bg-default p-2.5 transition"
        :class="[
          day.isToday && dragOverDateKey !== day.dateKey ? 'ring-1 ring-primary/60' : '',
          dragOverDateKey === day.dateKey ? 'ring-2 ring-primary bg-primary/5' : '',
        ]"
        @dragover="onDayDragOver($event, day.dateKey)"
        @dragenter="onDayDragOver($event, day.dateKey)"
        @dragleave="onDayDragLeave($event, day.dateKey)"
        @drop="onDayDrop($event, day.dateKey)"
      >
        <header class="mb-2.5 flex items-center justify-between border-b border-default pb-2">
          <div class="flex items-baseline gap-1.5">
            <span class="text-sm font-bold text-slate-900 dark:text-slate-100">{{ day.shortLabel }}</span>
            <span class="text-xs text-muted">{{ day.displayDate }}</span>
          </div>
          <UBadge color="neutral" variant="soft" size="xs">{{ day.cards.length }}</UBadge>
        </header>

        <div
          v-if="!day.cards.length"
          class="flex flex-1 items-center justify-center rounded-lg py-6 text-center text-xs text-muted"
          :class="draggingCardUid ? 'border border-dashed border-primary/40' : ''"
        >
          {{ dragOverDateKey === day.dateKey ? 'Drop to schedule here' : 'No scheduled items' }}
        </div>

        <div v-else class="flex flex-col gap-2">
          <div
            v-for="card in day.cards"
            :key="card.uid"
            role="button"
            tabindex="0"
            :draggable="isCardMovable(card) && reschedulingCardUid !== card.uid"
            :title="isCardMovable(card) ? 'Drag to change posting date or click to open' : 'Click to view post'"
            class="w-full rounded-lg border p-2.5 text-left transition focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            :class="[
              CATEGORY_CARD_CLASSES[card.category],
              isCardMovable(card) ? 'cursor-grab active:cursor-grabbing' : 'cursor-pointer',
              draggingCardUid === card.uid ? 'opacity-50 scale-[0.98]' : '',
              reschedulingCardUid === card.uid ? 'opacity-70 pointer-events-none' : '',
            ]"
            @dragstart="onCardDragStart($event, card)"
            @dragend="onCardDragEnd"
            @click="handleCardClick(card)"
            @keydown.enter.prevent="handleCardClick(card)"
            @keydown.space.prevent="handleCardClick(card)"
          >
            <div class="flex items-start justify-between gap-1">
              <div class="flex flex-wrap items-center gap-1">
                <GripVertical
                  v-if="isCardMovable(card)"
                  class="h-3.5 w-3.5 shrink-0 text-slate-400"
                />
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

            <p
              class="mt-1.5 truncate text-xs font-semibold text-slate-900 dark:text-slate-100"
              :title="card.accountUrl ? `${card.accountName} (${card.accountUrl})` : card.accountName"
            >
              <span class="font-normal text-slate-500 dark:text-slate-400">Post to:</span> {{ card.accountName }}
            </p>
            <p
              v-if="card.accountIdentifier"
              class="truncate font-mono text-[11px] text-emerald-700 dark:text-emerald-400"
              :title="card.accountUrl || card.accountIdentifier"
            >
              {{ card.accountIdentifier }}
            </p>
            <p class="truncate text-[11px] text-slate-600 dark:text-slate-400">
              {{ card.platformName }}<template v-if="card.category === 'social'"> · {{ card.websiteName }}</template>
            </p>
            <p v-if="card.category === 'social'" class="mt-1 text-[11px] text-muted">
              {{ card.slot && !card.slot.social_post_id
                ? (card.approvable ? 'Review topic and generate' : card.slot.approved_for_generation ? 'Topic approved' : 'View details')
                : 'View post and image' }}
            </p>
            <UButton v-if="card.slot && ['failed', 'awaiting_source_update', 'cancelled'].includes(card.slot.status)"
              class="mt-1" size="xs" variant="outline" :loading="retrying === card.slot.id"
              @keydown.stop
              @click.stop="retrySlot(card.slot.id)">
              Retry post
            </UButton>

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

            <UButton
              v-if="card.rawStatus === 'awaiting_source_update' && !card.articleId && !card.slot"
              class="mt-2"
              variant="outline"
              size="xs"
              :loading="reschedulingCardUid === card.uid"
              @keydown.stop
              @click.stop="rescheduleCardToDate(card, day.dateKey)"
            >Recheck match</UButton>

            <div class="mt-2 flex items-center justify-between border-t border-black/5 pt-1.5 text-[11px] text-slate-600 dark:border-white/10 dark:text-slate-400">
              <span>{{ card.timeLabel }}</span>
              <span class="truncate pl-2">{{ card.contentType === 'random' ? 'Random' : card.websiteName }}</span>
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
          :draggable="isCardMovable(card) && reschedulingCardUid !== card.uid"
          class="rounded-lg border p-2.5 text-left transition focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          :class="[
            CATEGORY_CARD_CLASSES[card.category],
            isCardMovable(card) ? 'cursor-grab active:cursor-grabbing' : 'cursor-pointer',
            draggingCardUid === card.uid ? 'opacity-50' : '',
          ]"
          @dragstart="onCardDragStart($event, card)"
          @dragend="onCardDragEnd"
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
          <p
            class="mt-1.5 truncate text-xs font-semibold"
            :title="card.accountUrl ? `${card.accountName} (${card.accountUrl})` : card.accountName"
          >
            <span class="font-normal text-muted">Post to:</span> {{ card.accountName }} · {{ card.platformName }}
          </p>
          <p v-if="card.accountIdentifier" class="truncate font-mono text-[11px] text-emerald-700 dark:text-emerald-400">
            {{ card.accountIdentifier }}
          </p>
          <p class="mt-1 text-xs font-medium">
            <template v-if="card.contentType === 'backlink'">Backlink — {{ card.targetWebsiteName || card.websiteName }}</template>
            <template v-else>Random</template>
          </p>
          <p class="mt-1 line-clamp-1 text-[11px] text-muted">{{ card.title }}</p>
        </div>
      </div>
    </UCard>

    <PlannerSocialPostModal
      v-model:open="socialModalOpen"
      :card="selectedSocialCard"
      :busy="actionBusy || approving || retrying !== null"
      :generating-image="generatingSocialImage"
      :load-error="socialLoadError"
      @approve="approveSocialCard"
      @retry="retrySlot"
      @generate-image="generateSocialPostImage"
      @refresh="loadWeekData(true)"
    />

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
            <span class="text-xs text-muted">{{ selectedTopicCard.contentType === 'random' ? 'Random' : selectedTopicCard.websiteName }}</span>
          </div>

          <p v-if="selectedTopicCard.rawStatus === 'awaiting_source_update'" class="text-sm">
            An eligible match must start on a later Manila date than this post.
            <NuxtLink class="text-primary underline" to="/content-sources">Check source records</NuxtLink>
          </p>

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

          <div
            v-if="isCardMovable(selectedTopicCard)"
            class="flex flex-wrap items-end gap-2 rounded-lg border border-default p-3"
          >
            <div class="flex-1 min-w-[160px]">
              <label class="block text-xs font-medium text-muted">Move posting date ({{ PLANNER_TIMEZONE }})</label>
              <input
                v-model="topicRescheduleDate"
                type="date"
                class="mt-1 h-8 w-full rounded-md border border-slate-200 bg-white px-2 text-xs dark:border-slate-700 dark:bg-slate-950"
              >
            </div>
            <UButton
              color="neutral"
              variant="outline"
              size="xs"
              :loading="reschedulingCardUid === selectedTopicCard.uid"
              :disabled="!topicRescheduleDate || (topicRescheduleDate === selectedTopicCard.dateKey && selectedTopicCard.rawStatus !== 'awaiting_source_update')"
              @click="saveTopicModalReschedule"
            >
              {{ selectedTopicCard.rawStatus === 'awaiting_source_update' && topicRescheduleDate === selectedTopicCard.dateKey ? 'Recheck match' : 'Update Date' }}
            </UButton>
          </div>

          <div class="flex flex-wrap gap-2 pt-2">
            <UButton v-if="selectedTopicCard.rawStatus !== 'awaiting_source_update'" color="primary" size="sm" :loading="actionBusy" @click="openOrCreateArticleForTopic">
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
                {{ selectedManualCard.contentType === 'random' ? 'Random' : selectedManualCard.websiteName }} · {{ mediumPostTypes[selectedManualCard.manualTask.post_type] }}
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

    <AppConfirmDialog
      v-model:open="clearConfirmOpen"
      title="Clear weekly plan?"
      :description="clearConfirmDescription"
      confirm-label="Clear Plan"
      confirm-color="error"
      :loading="clearing"
      @confirm="clearWeeklyPlan"
    />
  </div>
</template>
