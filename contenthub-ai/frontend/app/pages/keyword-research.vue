<script setup lang="ts">
import { DateTime } from 'luxon'
import { CalendarPlus, RefreshCw, Save, Sparkles } from 'lucide-vue-next'
import { extractErrorMessage, formatDateTime } from '~/utils/format'
import { articleRouteForScope } from '~/utils/articleScope'
import { formatUtcForLocalInput, localInputToUtcIso } from '~/utils/ai'
import { mediumPostTypes } from '~/utils/mediums'
import type { ApprovedKeywordMapEntry, KeywordMapListResponse } from '~/types/api'
import type { ContentSource } from '~/types/contentSources'
import type { Medium, MediumPostType } from '~/types/mediums'

interface Opportunity {
  id: number
  keyword: string
  opportunity_type: string
  target_url: string | null
  score: number
  status: string
  evidence_json: {
    source?: string
    reasons?: string[]
    recommendation?: string
    clicks?: number
    impressions?: number
    ctr?: number
    average_position?: number
  }
}

interface KeywordConflict {
  keyword: string
  search_intents: string[]
  competing_urls: Array<{ url: string; title: string; matched_keyword: string }>
  search_console_evidence: Array<{ url: string; clicks: number; impressions: number }>
  mapping_evidence: string
  recommended_target_url: string | null
  recommendation: string
}

interface Topic {
  id: number
  title: string
  focus_keyphrase: string
  secondary_keywords_json: string[]
  content_category: string | null
  status: string
  target_publish_at: string | null
  target_url: string | null
  article_type: string
  medium_id: number | null
  post_type: MediumPostType | null
  target_content_id: number | null
  content_source_id: number | null
  brief_json: {
    outline?: string[]
    target_word_count?: number
    audience?: string | null
    tone?: string | null
    blog_generation_issues?: string[]
  } | null
}

interface EditorialPlan {
  id: number
  title: string
  plan_type: string
  medium_id: number | null
  post_type: MediumPostType | null
  starts_at: string
  ends_at: string
  status: string
}

interface EditorialPreferences {
  primary_language: string
  secondary_languages: string[]
  target_country: string
  target_audience: string
  writing_tone: string
  content_categories: string[]
  default_article_length: number
  articles_per_week: number
  articles_per_month: number
  publication_days: number[]
  publication_times: string[]
  default_author: string
  editorial_guidelines: string
  restricted_topics: string[]
  required_disclaimers: string[]
  internal_linking_requirements: string
  seo_preferences: Record<string, unknown>
  article_structure_preferences: string
  image_requirements: string
}

interface EditorialPreferencesResponse extends Omit<
  EditorialPreferences,
  'target_country' | 'target_audience' | 'writing_tone' | 'default_author' | 'editorial_guidelines' | 'internal_linking_requirements' | 'article_structure_preferences' | 'image_requirements'
> {
  target_country: string | null
  target_audience: string | null
  writing_tone: string | null
  default_author: string | null
  editorial_guidelines: string | null
  internal_linking_requirements: string | null
  article_structure_preferences: string | null
  image_requirements: string | null
}

const { request } = useApiClient()
const route = useRoute()
const router = useRouter()
const uiStore = useUiStore()
const toast = useToast()
const mediumApi = useMediumsApi()
const sourceApi = useContentSourcesApi()
const editorialMediums = ref<Medium[]>([])
const contentSources = ref<ContentSource[]>([])
const destinationError = ref('')
const mediumChoices = computed(() => [
  { label: 'Website editorial queue', value: 0 },
  ...editorialMediums.value.map(medium => ({ label: `${medium.account_name} · ${medium.platform_name}`, value: medium.id })),
])
const postTypeChoices = Object.entries(mediumPostTypes).map(([value, label]) => ({ value, label }))
const planMedium = ref(0)
const planPostType = ref<MediumPostType>('backlink_post')
const topicMedium = ref(0)
const topicPostType = ref<MediumPostType>('backlink_post')
const topicSource = ref(0)
const topicTarget = ref(0)
const targetSearch = ref('')
const approvedTargets = ref<ApprovedKeywordMapEntry[]>([])
const targetTotal = ref(0)
const loadingTargets = ref(false)
const targetError = ref('')
const matchingSources = computed(() => contentSources.value.filter(source => !source.medium_ids.length || source.medium_ids.includes(topicMedium.value)))
let destinationVersion = 0
let targetVersion = 0

function mediumName(id: number) {
  return editorialMediums.value.find(medium => medium.id === id)?.account_name ?? `Medium #${id}`
}

async function loadDestinations(id: number) {
  const version = ++destinationVersion
  const [mediums, sources] = await Promise.allSettled([
    mediumApi.list({ category: 'editorial', website_id: id, is_active: true }),
    sourceApi.list({ website_id: id }),
  ])
  if (version !== destinationVersion || websiteId.value !== id) return
  if (mediums.status === 'fulfilled') editorialMediums.value = mediums.value.items
  if (sources.status === 'fulfilled') contentSources.value = sources.value.filter(source => source.is_active && !source.archived_at)
  if (mediums.status === 'rejected' || sources.status === 'rejected') {
    destinationError.value = 'Some destinations or content sources could not be loaded.'
  }
}

async function searchApprovedTargets() {
  const id = websiteId.value
  if (id === null) return
  const version = ++targetVersion
  loadingTargets.value = true
  targetError.value = ''
  try {
    const data = await request<KeywordMapListResponse>('/api/v1/content-approvals/keyword-map', {
      query: {
        website_id: id,
        approved_only: true,
        exclude_backlink_excluded: true,
        page: 1,
        page_size: 100,
        search: targetSearch.value.trim() || undefined,
      },
    })
    if (version !== targetVersion || websiteId.value !== id) return
    const selected = approvedTargets.value.find(entry => entry.content_id === topicTarget.value)
    approvedTargets.value = selected && !data.items.some(entry => entry.content_id === selected.content_id)
      ? [selected, ...data.items]
      : data.items
    targetTotal.value = data.meta.total_items
  }
  catch (error) {
    if (version === targetVersion && websiteId.value === id) targetError.value = extractErrorMessage(error, 'Could not load approved targets.')
  }
  finally {
    if (version === targetVersion) loadingTargets.value = false
  }
}
const websiteId = computed(() => uiStore.selectedWebsiteId)
const websiteChoices = computed(() => uiStore.websitesCatalog.map(site => ({
  label: site.name,
  value: site.id,
})))
const opportunities = ref<Opportunity[]>([])
const topics = ref<Topic[]>([])
const topicPage = ref(1)
const topicTotal = ref(0)
const topicPageSize = 50
const plans = ref<EditorialPlan[]>([])
const preferences = ref<EditorialPreferences | null>(null)
const preferenceLists = reactive({
  secondaryLanguages: '',
  contentCategories: '',
  publicationDays: '',
  publicationTimes: '',
  restrictedTopics: '',
  requiredDisclaimers: '',
  seoPreferences: '{}',
})
const loading = ref(false)
const busy = ref(false)
const errorMessage = ref('')
const manualTitle = ref('')
const manualKeyword = ref('')
const manualSecondaryKeywords = ref('')
const manualCategory = ref('')
const manualPublishAt = ref('')
const editingTopic = ref<Topic | null>(null)
const topicForm = ref<HTMLFormElement | null>(null)
const topicError = ref('')
const suggestingTopics = ref(false)
const topicSuggestHint = ref('')
const topicSuggestMessage = ref('')
const topicSuggestUsedLocalAi = ref(false)
const topicSuggestions = ref<Array<{
  title: string
  focus_keyphrase: string
  secondary_keywords: string[]
  content_category: string | null
  article_type: 'article' | 'content_update'
  target_url: string | null
  post_type: MediumPostType
  angle: string
  source: string
}>>([])
const preferenceError = ref('')
const researchKeyword = ref('')
const researchResults = ref<Array<{ keyword: string; search_intent: string; source: string; target_url: string | null }>>([])
const trendsGeo = ref('US')
const trendsResults = ref<Array<{ keyword: string; published_at: string | null }>>([])
const planType = ref<'weekly' | 'monthly' | 'custom'>('weekly')
const planStart = ref('')
const planEnd = ref('')
const contentGaps = ref<Array<{ topic: string; search_intent: string; type: string }>>([])
const cannibalization = ref<KeywordConflict[]>([])
const insightsLoaded = ref(false)
const insightErrors = ref<string[]>([])
const loadingOpportunities = ref(false)
const opportunityError = ref('')
const loadingInsights = ref(false)
const topicTransitions: Record<string, string[]> = {
  idea: ['planned', 'in_progress', 'pending_review', 'archived', 'rejected'],
  planned: ['idea', 'in_progress', 'pending_review', 'archived', 'rejected'],
  in_progress: ['draft', 'pending_review', 'archived'],
  draft: ['in_progress', 'pending_review', 'archived'],
  pending_review: ['rejected', 'in_progress'],
  approved: ['scheduled', 'published', 'needs_update', 'archived'],
  scheduled: ['approved', 'published'],
  published: ['needs_update', 'archived'],
  needs_update: ['in_progress', 'draft', 'archived'],
  archived: ['idea'],
  rejected: ['idea', 'archived'],
}
const approvableTopicStates = new Set(['idea', 'planned', 'in_progress', 'draft', 'pending_review'])
let loadVersion = 0
let topicLoadVersion = 0

function applyPreferences(response: EditorialPreferencesResponse) {
  preferences.value = {
    ...response,
    target_country: response.target_country ?? '',
    target_audience: response.target_audience ?? '',
    writing_tone: response.writing_tone ?? '',
    default_author: response.default_author ?? '',
    editorial_guidelines: response.editorial_guidelines ?? '',
    internal_linking_requirements: response.internal_linking_requirements ?? '',
    article_structure_preferences: response.article_structure_preferences ?? '',
    image_requirements: response.image_requirements ?? '',
  }
  syncPreferenceLists(preferences.value)
}

async function load() {
  const id = websiteId.value
  const version = ++loadVersion
  if (id === null) return
  loading.value = true
  errorMessage.value = ''
  const isCurrent = () => version === loadVersion && id === websiteId.value
  void request<{ items: Opportunity[] }>(`/api/v1/seo/websites/${id}/opportunities`)
    .then((result) => {
      if (isCurrent()) opportunities.value = result.items
    })
    .catch((error) => {
      if (isCurrent()) {
        toast.add({
          title: 'Keyword opportunities unavailable',
          description: extractErrorMessage(error, 'Could not load saved keyword opportunities.'),
          color: 'error',
        })
      }
    })
  const root = `/api/v1/editorial/websites/${id}`
  const [topicResult, preferencesResult, planResult] = await Promise.allSettled([
    loadTopics(topicPage.value),
    request<EditorialPreferencesResponse>(`${root}/settings`),
    request<EditorialPlan[]>(`${root}/plans`),
  ])
  if (!isCurrent()) return
  if (preferencesResult.status === 'fulfilled') applyPreferences(preferencesResult.value)
  if (planResult.status === 'fulfilled') plans.value = planResult.value
  const failure = [topicResult, preferencesResult, planResult].find(result => result.status === 'rejected')
  if (failure?.status === 'rejected') {
    errorMessage.value = extractErrorMessage(failure.reason, 'Could not load all editorial data.')
  }
  loading.value = false
}

async function loadTopics(page: number) {
  const id = websiteId.value
  const version = ++topicLoadVersion
  if (id === null) return
  const result = await request<{ items: Topic[]; meta: { total_items: number } }>(
    `/api/v1/editorial/websites/${id}/topics`,
    { query: { page, page_size: topicPageSize } },
  )
  if (id !== websiteId.value || version !== topicLoadVersion) return
  topics.value = result.items
  topicTotal.value = result.meta.total_items
  topicPage.value = page
}

async function changeTopicPage(page: number) {
  const id = websiteId.value
  try {
    await loadTopics(page)
  }
  catch (error) {
    if (id === websiteId.value) {
      topicError.value = extractErrorMessage(error, 'Could not load this page of topics.')
    }
  }
}

async function analyzeOpportunities() {
  const id = websiteId.value
  if (id === null) return
  loadingOpportunities.value = true
  opportunityError.value = ''
  try {
    const response = await request<{ items: Opportunity[] }>(
      `/api/v1/seo/websites/${id}/opportunities/recompute`,
      { method: 'POST', query: { range: '90d' } },
    )
    if (id === websiteId.value) opportunities.value = response.items
  }
  catch (err) {
    if (id === websiteId.value) {
      opportunityError.value = extractErrorMessage(err, 'Could not analyze keyword opportunities.')
    }
  }
  finally {
    if (id === websiteId.value) loadingOpportunities.value = false
  }
}

async function createPlan() {
  const id = websiteId.value
  const type = planType.value
  if (id === null) return
  const zone = planMedium.value ? 'Asia/Manila' : 'local'
  const now = DateTime.now().setZone(zone)
  let start = now
  let end = now
  if (type === 'weekly') {
    start = now.plus({ days: 1 }).startOf('day')
    end = start.plus({ days: 6 }).endOf('day')
  }
  else if (type === 'monthly') {
    start = now.plus({ months: 1 }).startOf('month')
    end = start.endOf('month')
  }
  else {
    start = DateTime.fromISO(planStart.value, { zone }).startOf('day')
    end = DateTime.fromISO(planEnd.value, { zone }).endOf('day')
  }
  if (!start.isValid || !end.isValid || end < start) {
    toast.add({ title: 'Choose a valid plan date range', color: 'error' })
    return
  }
  busy.value = true
  try {
    const plan = await request<EditorialPlan>(`/api/v1/editorial/websites/${id}/plans`, {
      method: 'POST',
      body: {
        plan_type: type,
        ...(planMedium.value ? { medium_id: planMedium.value, post_type: planPostType.value } : {}),
        starts_at: start.toUTC().toISO(),
        ends_at: end.toUTC().toISO(),
      },
    })
    if (websiteId.value === id) {
      plans.value = [plan, ...plans.value.filter(item => item.id !== plan.id)]
      toast.add({ title: 'Editorial plan created', color: 'success' })
      await changeTopicPage(1)
    }
  }
  catch (error) {
    toast.add({
      title: 'Plan creation failed',
      description: extractErrorMessage(error, 'Could not create an editorial plan.'),
      color: 'error',
    })
  }
  finally {
    busy.value = false
  }
}

async function loadGoogleTrends() {
  if (!websiteId.value) return
  busy.value = true
  try {
    const result = await request<{ items: Array<{ keyword: string; published_at: string | null }> }>(
      `/api/v1/seo/websites/${websiteId.value}/trends`,
      { query: { geo: trendsGeo.value.trim().toUpperCase() } },
    )
    trendsResults.value = result.items
    toast.add({ title: 'Google Trends loaded', color: 'success' })
  }
  catch (error) {
    toast.add({
      title: 'Google Trends unavailable',
      description: extractErrorMessage(error, 'Could not load Google Trends RSS.'),
      color: 'error',
    })
  }
  finally {
    busy.value = false
  }
}

function applySuggestedTopic(suggestion: (typeof topicSuggestions.value)[number]) {
  editingTopic.value = null
  manualTitle.value = suggestion.title
  manualKeyword.value = suggestion.focus_keyphrase
  manualSecondaryKeywords.value = suggestion.secondary_keywords.join(', ')
  manualCategory.value = suggestion.content_category ?? ''
  topicForm.value?.querySelector('input')?.focus()
}

async function suggestTopicsWithLocalAi() {
  const id = websiteId.value
  if (id === null || suggestingTopics.value) return
  suggestingTopics.value = true
  topicSuggestMessage.value = ''
  try {
    const res = await request<{
      items: typeof topicSuggestions.value
      used_localai: boolean
      model_name: string | null
      message: string | null
    }>(`/api/v1/editorial/websites/${id}/topics/suggest`, {
      method: 'POST',
      body: {
        post_type: topicMedium.value ? topicPostType.value : 'all',
        ...(topicMedium.value ? { medium_id: topicMedium.value } : {}),
        count: 5,
        ...(topicSuggestHint.value.trim() ? { seed_hint: topicSuggestHint.value.trim() } : {}),
      },
    })
    if (id !== websiteId.value) return
    topicSuggestions.value = res.items
    topicSuggestUsedLocalAi.value = res.used_localai
    topicSuggestMessage.value = res.message ?? ''
    if (!res.items.length) {
      toast.add({ title: 'No new topic ideas returned', color: 'warning' })
    }
  }
  catch (error) {
    if (id === websiteId.value) {
      toast.add({
        title: 'Topic suggestion failed',
        description: extractErrorMessage(error, 'Could not suggest topics right now.'),
        color: 'error',
      })
    }
  }
  finally {
    suggestingTopics.value = false
  }
}

async function saveSuggestedTopic(suggestion: (typeof topicSuggestions.value)[number]) {
  const id = websiteId.value
  if (id === null || busy.value) return
  busy.value = true
  topicError.value = ''
  try {
    const saved = await request<Topic>(`/api/v1/editorial/websites/${id}/topics`, {
      method: 'POST',
      body: {
        title: suggestion.title,
        focus_keyphrase: suggestion.focus_keyphrase,
        secondary_keywords: suggestion.secondary_keywords,
        content_category: suggestion.content_category,
      },
    })
    if (id === websiteId.value) {
      topicTotal.value++
      if (topicPage.value === 1) topics.value = [saved, ...topics.value].slice(0, topicPageSize)
      topicSuggestions.value = topicSuggestions.value.filter(item => item.title !== suggestion.title)
      toast.add({ title: 'Suggested topic added', color: 'success' })
      if (topicPage.value !== 1) await changeTopicPage(1)
    }
  }
  catch (error) {
    const message = extractErrorMessage(error, 'Could not save this suggested topic.')
    if (id === websiteId.value) topicError.value = message
    toast.add({ title: 'Could not add suggested topic', description: message, color: 'error' })
  }
  finally {
    busy.value = false
  }
}

async function addTopic() {
  const id = websiteId.value
  const topicId = editingTopic.value?.id
  if (id === null) return
  if (manualTitle.value.trim().length < 3) {
    topicError.value = 'Enter a topic title with at least three characters.'
    return
  }
  if (!topicId && topicMedium.value && (
    !manualPublishAt.value || (topicPostType.value === 'backlink_post' ? !topicTarget.value : !topicSource.value)
  )) {
    topicError.value = 'Choose a posting date and the approved target or source for this medium.'
    return
  }
  busy.value = true
  topicError.value = ''
  try {
    const route = `/api/v1/editorial/websites/${id}/topics` + (topicId ? `/${topicId}` : '')
    const saved = await request<Topic>(route, {
      method: topicId ? 'PATCH' : 'POST',
      body: {
        title: manualTitle.value.trim(),
        focus_keyphrase: manualKeyword.value.trim(),
        secondary_keywords: parseList(manualSecondaryKeywords.value),
        content_category: manualCategory.value.trim() || null,
        target_publish_at: manualPublishAt.value
          ? topicMedium.value
            ? localInputToUtcIso(manualPublishAt.value, 'Asia/Manila')
            : new Date(manualPublishAt.value).toISOString()
          : null,
        ...(!topicId && topicMedium.value ? {
          medium_id: topicMedium.value,
          post_type: topicPostType.value,
          target_content_id: topicPostType.value === 'backlink_post' ? topicTarget.value : null,
          content_source_id: topicPostType.value === 'random_post' ? topicSource.value : null,
        } : {}),
      },
    })
    if (id === websiteId.value) {
      if (topicId) {
        topics.value = topics.value.map(topic => topic.id === saved.id ? saved : topic)
      }
      else {
        topicTotal.value++
        if (topicPage.value === 1) topics.value = [saved, ...topics.value].slice(0, topicPageSize)
      }
      resetTopicForm()
      toast.add({ title: 'Editorial topic saved', color: 'success' })
      if (!topicId && topicPage.value !== 1) await changeTopicPage(1)
    }
  }
  catch (error) {
    if (id === websiteId.value) topicError.value = extractErrorMessage(error, 'Could not save this topic.')
  }
  finally {
    busy.value = false
  }
}

function resetTopicForm() {
  editingTopic.value = null
  manualTitle.value = ''
  manualKeyword.value = ''
  manualSecondaryKeywords.value = ''
  manualCategory.value = ''
  manualPublishAt.value = ''
  topicMedium.value = 0
  topicPostType.value = 'backlink_post'
  topicTarget.value = 0
  topicSource.value = 0
  topicError.value = ''
}

function editTopic(topic: Topic) {
  editingTopic.value = topic
  manualTitle.value = topic.title
  manualKeyword.value = topic.focus_keyphrase
  manualSecondaryKeywords.value = topic.secondary_keywords_json.join(', ')
  manualCategory.value = topic.content_category ?? ''
  const date = topic.target_publish_at ? new Date(topic.target_publish_at) : null
  topicMedium.value = topic.medium_id ?? 0
  topicPostType.value = topic.post_type ?? 'backlink_post'
  topicTarget.value = topic.target_content_id ?? 0
  topicSource.value = topic.content_source_id ?? 0
  manualPublishAt.value = date
    ? topic.medium_id
      ? formatUtcForLocalInput(topic.target_publish_at)
      : new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
    : ''
  topicForm.value?.querySelector('input')?.focus()
}

function topicStatusOptions(status: string) {
  return [status, ...(topicTransitions[status] || [])].map(value => ({
    label: value === 'needs_review' ? 'Needs Review' : value.replaceAll('_', ' '),
    value,
  }))
}

async function openArticleReview(topic: Topic) {
  const id = websiteId.value
  if (id === null || busy.value) return
  busy.value = true
  topicError.value = ''
  try {
    const article = await request<{ id: number }>(`/api/v1/editorial/websites/${id}/topics/${topic.id}/article`, {
      method: 'POST',
    })
    if (id === websiteId.value) {
      await router.push({
        path: articleRouteForScope(topic.medium_id ? 'medium' : 'website'),
        query: { website_id: String(id), id: String(article.id) },
      })
    }
  }
  catch (error) {
    if (id === websiteId.value) topicError.value = extractErrorMessage(error, 'Could not open the article for review.')
  }
  finally {
    busy.value = false
  }
}

async function updateTopicStatus(topic: Topic, status: string) {
  const id = websiteId.value
  if (id === null || status === topic.status) return
  busy.value = true
  topicError.value = ''
  try {
    const saved = await request<Topic>(`/api/v1/editorial/websites/${id}/topics/${topic.id}`, {
      method: 'PATCH',
      body: { status },
    })
    if (id === websiteId.value) {
      topics.value = topics.value.map(item => item.id === saved.id ? saved : item)
      if (topic.status === 'awaiting_source_update' && saved.status === 'planned') {
        toast.add({ title: 'Match verified. Review the planned topic before approval.', color: 'success' })
      }
      else if (saved.status === 'approved') {
        toast.add({ title: 'Topic approved', color: 'success' })
      }
    }
  }
  catch (error) {
    if (id === websiteId.value) topicError.value = extractErrorMessage(error, 'Could not change this topic status.')
  }
  finally {
    busy.value = false
  }
}

async function removeTopic(topic: Topic) {
  const id = websiteId.value
  if (id === null || busy.value || topic.status === 'published') return
  busy.value = true
  topicError.value = ''
  try {
    await request(`/api/v1/editorial/websites/${id}/topics/${topic.id}`, {
      method: 'DELETE',
    })
    if (id === websiteId.value) {
      topics.value = topics.value.filter(item => item.id !== topic.id)
      topicTotal.value = Math.max(0, topicTotal.value - 1)
      toast.add({ title: 'Topic removed', description: `"${topic.title}" was deleted.`, color: 'success' })
      if (!topics.value.length && topicPage.value > 1) {
        await loadTopics(topicPage.value - 1)
      }
    }
  }
  catch (error) {
    const message = extractErrorMessage(error, 'Could not remove this topic.')
    if (id === websiteId.value) topicError.value = message
    toast.add({ title: 'Could not remove topic', description: message, color: 'error' })
  }
  finally {
    busy.value = false
  }
}

async function generateBrief(topic: Topic) {
  const id = websiteId.value
  if (id === null) return
  busy.value = true
  topicError.value = ''
  try {
    const saved = await request<Topic>(
      `/api/v1/editorial/websites/${id}/topics/${topic.id}/brief`,
      { method: 'POST' },
    )
    if (id === websiteId.value) {
      topics.value = topics.value.map(item => item.id === saved.id ? saved : item)
      toast.add({ title: 'Article brief saved', color: 'success' })
    }
  }
  catch (error) {
    if (id === websiteId.value) {
      topicError.value = extractErrorMessage(error, 'Could not generate this brief.')
    }
  }
  finally {
    busy.value = false
  }
}

async function updateOpportunity(item: Opportunity, status: 'accepted' | 'saved' | 'dismissed') {
  if (!websiteId.value) return
  try {
    await request(`/api/v1/seo/websites/${websiteId.value}/opportunities/${item.id}`, {
      method: 'PATCH',
      body: { status },
    })
    await load()
  }
  catch (error) {
    toast.add({
      title: 'Opportunity not updated',
      description: extractErrorMessage(error, 'Could not update this opportunity.'),
      color: 'error',
    })
  }
}

async function savePreferences() {
  const id = websiteId.value
  if (id === null || !preferences.value) return
  busy.value = true
  preferenceError.value = ''
  try {
    const publicationDaysText = parseList(preferenceLists.publicationDays)
    if (publicationDaysText.some(day => !/^[0-6]$/.test(day))) {
      throw new Error('Publication days must be numbers from 0 (Monday) to 6 (Sunday).')
    }
    let seoPreferences: unknown = {}
    try {
      if (preferenceLists.seoPreferences.trim()) {
        seoPreferences = JSON.parse(preferenceLists.seoPreferences)
      }
    }
    catch {
      throw new Error('Enter valid JSON for SEO preferences or leave the field blank.')
    }
    if (!seoPreferences || typeof seoPreferences !== 'object' || Array.isArray(seoPreferences)) {
      throw new Error('SEO preferences must be a JSON object.')
    }
    const saved = await request<EditorialPreferencesResponse>(
      `/api/v1/editorial/websites/${id}/settings`,
      {
        method: 'PUT',
        body: {
          ...preferences.value,
          secondary_languages: parseList(preferenceLists.secondaryLanguages),
          content_categories: parseList(preferenceLists.contentCategories),
          publication_days: publicationDaysText.map(Number),
          publication_times: parseList(preferenceLists.publicationTimes),
          restricted_topics: parseList(preferenceLists.restrictedTopics),
          required_disclaimers: parseList(preferenceLists.requiredDisclaimers),
          seo_preferences: seoPreferences,
        },
      },
    )
    if (id === websiteId.value) {
      applyPreferences(saved)
      toast.add({ title: 'Editorial settings saved', color: 'success' })
    }
  }
  catch (error) {
    if (id === websiteId.value) {
      preferenceError.value = extractErrorMessage(error, 'Could not save editorial settings.')
    }
  }
  finally {
    busy.value = false
  }
}

function parseList(value: string) {
  return [...new Set(value.split(/[,\n]/).map(item => item.trim()).filter(Boolean))]
}

function syncPreferenceLists(value: EditorialPreferences) {
  preferenceLists.secondaryLanguages = value.secondary_languages.join(', ')
  preferenceLists.contentCategories = value.content_categories.join(', ')
  preferenceLists.publicationDays = value.publication_days.join(', ')
  preferenceLists.publicationTimes = value.publication_times.join(', ')
  preferenceLists.restrictedTopics = value.restricted_topics.join(', ')
  preferenceLists.requiredDisclaimers = value.required_disclaimers.join(', ')
  preferenceLists.seoPreferences = JSON.stringify(value.seo_preferences, null, 2)
}

async function researchEnteredKeyword() {
  if (!websiteId.value || !researchKeyword.value.trim()) return
  busy.value = true
  try {
    const result = await request<{ items: typeof researchResults.value }>(
      `/api/v1/seo/websites/${websiteId.value}/keyword-research`,
      { method: 'POST', body: { keyword: researchKeyword.value.trim() } },
    )
    researchResults.value = result.items
  }
  catch (error) {
    toast.add({
      title: 'Keyword research unavailable',
      description: extractErrorMessage(error, 'Could not retrieve keyword suggestions.'),
      color: 'error',
    })
  }
  finally {
    busy.value = false
  }
}

async function loadInsights() {
  const id = websiteId.value
  if (id === null) return
  loadingInsights.value = true
  insightErrors.value = []
  const [gaps, conflicts] = await Promise.allSettled([
    request<{ items: typeof contentGaps.value }>(`/api/v1/seo/websites/${id}/content-gaps`),
    request<{ items: KeywordConflict[] }>(`/api/v1/seo/websites/${id}/cannibalization`),
  ])
  if (id !== websiteId.value) return
  if (gaps.status === 'fulfilled') contentGaps.value = gaps.value.items
  else insightErrors.value.push(extractErrorMessage(gaps.reason, 'Could not load content gaps.'))
  if (conflicts.status === 'fulfilled') cannibalization.value = conflicts.value.items
  else insightErrors.value.push(
    extractErrorMessage(conflicts.reason, 'Could not analyze keyword cannibalization.'),
  )
  insightsLoaded.value = true
  loadingInsights.value = false
}

watch(websiteId, () => {
  contentGaps.value = []
  cannibalization.value = []
  insightErrors.value = []
  insightsLoaded.value = false
  loadingInsights.value = false
  opportunityError.value = ''
  loadingOpportunities.value = false
})

watch(websiteId, () => {
  loading.value = false
  errorMessage.value = ''
  opportunities.value = []
  topics.value = []
  topicPage.value = 1
  topicTotal.value = 0
  plans.value = []
  preferences.value = null
  preferenceError.value = ''
  editorialMediums.value = []
  contentSources.value = []
  approvedTargets.value = []
  destinationError.value = ''
  targetError.value = ''
  targetSearch.value = ''
  targetTotal.value = 0
  planMedium.value = 0
  resetTopicForm()
  if (websiteId.value !== null) void loadDestinations(websiteId.value)
  void load()
}, { immediate: true })
watch([topicMedium, topicPostType], () => {
  if (editingTopic.value) return
  topicSource.value = 0
  topicTarget.value = 0
  if (topicMedium.value && topicPostType.value === 'backlink_post' && !approvedTargets.value.length) {
    void searchApprovedTargets()
  }
})
watch(websiteId, (id) => {
  const value = id === null ? undefined : String(id)
  if (route.query.website_id !== value) {
    void router.replace({ query: { ...route.query, website_id: value } })
  }
})
onMounted(async () => {
  const requested = typeof route.query.website_id === 'string' ? Number(route.query.website_id) : 0
  if (!uiStore.filtersLoaded) await uiStore.refreshGlobalSelectors()
  if (uiStore.websitesCatalog.some(site => site.id === requested)) {
    uiStore.setWebsiteFilter(requested)
  }
  else if (websiteId.value !== null && route.query.website_id !== String(websiteId.value)) {
    void router.replace({ query: { ...route.query, website_id: String(websiteId.value) } })
  }
})
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 class="text-2xl font-semibold text-slate-900 dark:text-slate-100">Keyword Research</h1>
        <p class="mt-1 text-sm text-slate-600 dark:text-slate-400">
          Search Console evidence, keyword opportunities, content gaps, article topic creation, and website-specific planning.
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <USelect
          :model-value="websiteId ?? undefined"
          :items="websiteChoices"
          :disabled="!websiteChoices.length || busy"
          placeholder="Select website"
          aria-label="Editorial website"
          @update:model-value="uiStore.setWebsiteFilter($event)"
        />
        <USelect
          v-model="planType"
          :items="[
            { label: 'Weekly', value: 'weekly' },
            { label: 'Monthly', value: 'monthly' },
            { label: 'Custom dates', value: 'custom' },
          ]"
          :disabled="!websiteId || busy"
          aria-label="Editorial plan period"
        />
        <UButton :disabled="!websiteId || busy" @click="createPlan">
          <CalendarPlus class="mr-1 h-4 w-4" /> Create {{ planType }} plan
        </UButton>
      </div>
    </div>
    <div v-if="websiteId" class="flex flex-wrap gap-3">
      <label class="space-y-1 text-sm">
        <span>Plan destination</span>
        <USelect v-model="planMedium" class="block" :items="mediumChoices" />
      </label>
      <label v-if="planMedium" class="space-y-1 text-sm">
        <span>Plan post type</span>
        <USelect v-model="planPostType" class="block" :items="postTypeChoices" />
      </label>
      <UButton to="/mediums?category=editorial" color="neutral" variant="link" class="self-end">Manage Editorial Mediums</UButton>
    </div>
    <UAlert v-if="destinationError" color="warning" :description="destinationError" />
    <div v-if="websiteId && planType === 'custom'" class="flex flex-wrap gap-3">
      <label class="space-y-1 text-sm">
        <span>Plan start date</span>
        <UInput v-model="planStart" type="date" />
      </label>
      <label class="space-y-1 text-sm">
        <span>Plan end date</span>
        <UInput v-model="planEnd" type="date" :min="planStart || undefined" />
      </label>
    </div>
    <UAlert
      v-if="!websiteId"
      color="warning"
      title="Select a website"
      description="Choose a website to view and manage its editorial data."
    />
    <UAlert v-else-if="errorMessage" color="error" title="Editorial data unavailable" :description="errorMessage" />
    <template v-if="websiteId">
      <SearchConsoleResearchPanel :website-id="websiteId" />
      <section class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <div class="mb-4 flex flex-wrap items-center justify-between gap-3">
          <h2 class="font-semibold text-slate-900 dark:text-slate-100">Keyword opportunities</h2>
          <UButton color="neutral" variant="outline" :loading="loadingOpportunities" @click="analyzeOpportunities">
            <RefreshCw class="h-4 w-4" /> Analyze opportunities
          </UButton>
        </div>
        <UAlert v-if="opportunityError" color="error" title="Opportunity analysis failed" :description="opportunityError" />
        <div v-if="loading || loadingOpportunities" class="py-8 text-center text-sm text-slate-500">Loading opportunities…</div>
        <div v-else-if="!opportunities.length" class="py-8 text-center text-sm text-slate-500">
          Analyze your website's content, approved keyword mappings, and any saved Search Console data.
        </div>
        <div v-else class="divide-y divide-slate-100 dark:divide-slate-800">
          <div v-for="item in opportunities" :key="item.id" class="flex flex-wrap items-center justify-between gap-3 py-3">
            <div class="min-w-0">
              <p class="font-medium text-slate-900 dark:text-slate-100">{{ item.keyword }}</p>
              <p class="text-xs text-slate-500">
                {{ item.opportunity_type.replaceAll('_', ' ') }} · {{ item.status }}
                <a v-if="item.target_url" :href="item.target_url" target="_blank" rel="noopener noreferrer" class="ml-1 underline">Target page</a>
              </p>
              <p v-if="item.evidence_json.source" class="mt-1 text-xs text-slate-500">{{ item.evidence_json.source }}</p>
              <ul v-if="item.evidence_json.reasons?.length" class="mt-1 space-y-1 text-xs">
                <li v-for="reason in item.evidence_json.reasons" :key="reason">{{ reason }}</li>
              </ul>
              <p v-if="item.evidence_json.recommendation" class="mt-1 text-xs font-medium">
                {{ item.evidence_json.recommendation }}
              </p>
              <p v-if="item.evidence_json.impressions !== undefined" class="mt-1 text-xs tabular-nums">
                {{ item.evidence_json.clicks }} clicks · {{ item.evidence_json.impressions }} impressions
                <span v-if="item.evidence_json.ctr !== undefined"> · {{ (item.evidence_json.ctr * 100).toFixed(1) }}% CTR</span>
                <span v-if="item.evidence_json.average_position !== undefined"> · {{ item.evidence_json.average_position.toFixed(1) }} average position</span>
              </p>
            </div>
            <div class="flex items-center gap-2">
              <UBadge color="neutral" variant="subtle" title="Application priority score">Priority {{ Number(item.score).toFixed(0) }}</UBadge>
              <UButton size="xs" color="success" variant="soft" @click="updateOpportunity(item, 'accepted')">Accept</UButton>
              <UButton size="xs" color="neutral" variant="ghost" @click="updateOpportunity(item, 'saved')">Save</UButton>
              <UButton size="xs" color="error" variant="ghost" @click="updateOpportunity(item, 'dismissed')">Dismiss</UButton>
            </div>
          </div>
        </div>
      </section>
      <section class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <details>
          <summary class="cursor-pointer font-semibold text-slate-900 dark:text-slate-100">
            Website editorial settings
          </summary>
          <p class="mt-2 text-xs text-slate-500">
            Profile values are inherited unless overridden here. These preferences are website-scoped.
          </p>
          <form v-if="preferences" class="mt-4 grid gap-3 md:grid-cols-2" @submit.prevent="savePreferences">
            <label class="space-y-1 text-sm">
              <span>Primary language</span>
              <UInput v-model="preferences.primary_language" maxlength="32" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Secondary languages (comma-separated)</span>
              <UInput v-model="preferenceLists.secondaryLanguages" placeholder="es, fr" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Target country</span>
              <UInput v-model="preferences.target_country" maxlength="64" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Target audience</span>
              <UInput v-model="preferences.target_audience" maxlength="255" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Writing tone</span>
              <UInput v-model="preferences.writing_tone" maxlength="120" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Default article length (words)</span>
              <UInput v-model.number="preferences.default_article_length" type="number" min="300" max="6000" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Articles per week</span>
              <UInput v-model.number="preferences.articles_per_week" type="number" min="0" max="30" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Articles per month</span>
              <UInput v-model.number="preferences.articles_per_month" type="number" min="0" max="100" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Content categories (comma-separated)</span>
              <UInput v-model="preferenceLists.contentCategories" placeholder="Guides, Reviews" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Publication days (0 Monday – 6 Sunday)</span>
              <UInput v-model="preferenceLists.publicationDays" placeholder="1, 3, 5" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Publication times (comma-separated)</span>
              <UInput v-model="preferenceLists.publicationTimes" placeholder="09:00, 14:30" />
            </label>
            <label class="space-y-1 text-sm">
              <span>Default author</span>
              <UInput v-model="preferences.default_author" maxlength="150" />
            </label>
            <label class="space-y-1 text-sm md:col-span-2">
              <span>Editorial guidelines</span>
              <UTextarea v-model="preferences.editorial_guidelines" :rows="3" maxlength="8000" />
            </label>
            <label class="space-y-1 text-sm md:col-span-2">
              <span>Internal linking requirements</span>
              <UTextarea v-model="preferences.internal_linking_requirements" :rows="2" maxlength="2000" />
            </label>
            <label class="space-y-1 text-sm md:col-span-2">
              <span>Restricted topics (comma-separated)</span>
              <UInput v-model="preferenceLists.restrictedTopics" placeholder="Medical claims, unverified rumors" />
            </label>
            <label class="space-y-1 text-sm md:col-span-2">
              <span>Required disclaimers (comma-separated)</span>
              <UInput v-model="preferenceLists.requiredDisclaimers" placeholder="Add applicable disclosures" />
            </label>
            <label class="space-y-1 text-sm md:col-span-2">
              <span>Article structure preferences</span>
              <UTextarea v-model="preferences.article_structure_preferences" :rows="2" maxlength="4000" />
            </label>
            <label class="space-y-1 text-sm md:col-span-2">
              <span>Image requirements</span>
              <UTextarea v-model="preferences.image_requirements" :rows="2" maxlength="2000" />
            </label>
            <label class="space-y-1 text-sm md:col-span-2">
              <span>SEO preferences (JSON object)</span>
              <UTextarea
                v-model="preferenceLists.seoPreferences"
                :rows="3"
                maxlength="4000"
                placeholder='{"title_min":50,"title_max":60,"description_min":130,"description_max":160}'
              />
            </label>
            <UAlert v-if="preferenceError" class="md:col-span-2" color="error" :description="preferenceError" />
            <div class="md:col-span-2">
              <UButton type="submit" :disabled="busy"><Save class="mr-1 h-4 w-4" /> Save editorial settings</UButton>
            </div>
          </form>
        </details>
      </section>
      <section class="grid gap-5 lg:grid-cols-2">
        <div class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
          <h2 class="mb-3 font-semibold">Keyword research</h2>
          <form class="flex gap-2" @submit.prevent="researchEnteredKeyword">
            <UInput v-model="researchKeyword" required minlength="2" maxlength="255" placeholder="Enter a keyword" class="min-w-0 flex-1" />
            <UButton type="submit" :disabled="busy">Research</UButton>
          </form>
          <p class="mt-2 text-xs text-slate-500">Python normalizes and classifies existing site evidence; no search volume is fabricated.</p>
          <ul v-if="researchResults.length" class="mt-3 space-y-2 text-sm">
            <li v-for="item in researchResults" :key="`${item.keyword}:${item.source}`">
              <strong>{{ item.keyword }}</strong> · {{ item.search_intent }} · {{ item.source }}
            </li>
          </ul>
        </div>
        <div class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
          <h2 class="mb-3 font-semibold">Google Trends</h2>
          <form class="flex gap-2" @submit.prevent="loadGoogleTrends">
            <UInput
              v-model="trendsGeo"
              required
              minlength="2"
              maxlength="2"
              pattern="[A-Za-z]{2}"
              placeholder="Country code (US)"
              aria-label="Google Trends country code"
              class="w-36"
            />
            <UButton type="submit" :disabled="busy">Load trends</UButton>
          </form>
          <p class="mt-2 text-xs text-slate-500">
            Regional RSS trends are not search-volume metrics. Review each topic before planning.
          </p>
          <ul v-if="trendsResults.length" class="mt-3 space-y-2 text-sm">
            <li v-for="item in trendsResults" :key="`${item.keyword}:${item.published_at}`">
              <strong>{{ item.keyword }}</strong>
              <span v-if="item.published_at" class="ml-1 text-slate-500">· {{ item.published_at }}</span>
            </li>
          </ul>
        </div>
        <div class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
          <div class="mb-3 flex items-center justify-between gap-3">
            <h2 class="font-semibold">Content gaps and keyword cannibalization</h2>
            <UButton size="xs" color="neutral" variant="outline" :loading="loadingInsights" @click="loadInsights">Analyze</UButton>
          </div>
          <UAlert
            v-for="error in insightErrors"
            :key="error"
            color="warning"
            title="Some SEO insights could not be loaded"
            :description="error"
          />
          <p v-if="!insightsLoaded" class="text-sm text-slate-500">
            Check content gaps and find approved pages with the same primary keyword.
          </p>
          <p v-else-if="!contentGaps.length && !cannibalization.length && !insightErrors.length" class="text-sm text-slate-500">
            No content gaps or shared primary keywords found.
          </p>
          <ul class="space-y-3 text-sm">
            <li v-for="item in contentGaps" :key="`${item.topic}:${item.type}`">
              Gap: {{ item.topic }} · {{ item.search_intent }}
            </li>
            <li v-for="(item, index) in cannibalization" :key="`${item.keyword}:${index}`">
              <details class="rounded-md border border-default p-3">
                <summary class="cursor-pointer font-medium">
                  {{ item.keyword }} · {{ item.competing_urls.length }} pages share this primary keyword
                </summary>
                <p class="my-2 text-xs text-slate-500">{{ item.mapping_evidence }}</p>
                <ul class="space-y-2">
                  <li v-for="(page, pageIndex) in item.competing_urls" :key="page.url" class="text-xs">
                    <span class="break-all">{{ page.url }}</span>
                    <span class="text-slate-500"> · {{ item.search_intents[pageIndex] }} intent</span>
                    <span v-if="page.matched_keyword"> · Primary keyword {{ page.matched_keyword }}</span>
                  </li>
                </ul>
                <ul v-if="item.search_console_evidence.length" class="mt-2 space-y-2 text-xs">
                  <li v-for="evidence in item.search_console_evidence" :key="evidence.url" class="break-all">
                    Search Console · {{ evidence.url }} · {{ evidence.clicks }} clicks · {{ evidence.impressions }} impressions
                  </li>
                </ul>
                <p v-if="item.recommended_target_url" class="mt-2 break-all text-xs">
                  Suggested target: {{ item.recommended_target_url }}
                </p>
                <p class="mt-2 text-xs text-slate-500">{{ item.recommendation }}</p>
              </details>
            </li>
          </ul>
        </div>
      </section>
      <section class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <div class="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 class="font-semibold text-slate-900 dark:text-slate-100">Editorial topics</h2>
          <div class="flex flex-wrap items-center gap-2">
            <UInput
              v-model="topicSuggestHint"
              size="sm"
              placeholder="Optional focus or instruction..."
              class="w-56"
              @keydown.enter.prevent="suggestTopicsWithLocalAi"
            />
            <UButton
              type="button"
              size="sm"
              color="primary"
              variant="soft"
              :loading="suggestingTopics"
              :disabled="busy"
              @click="suggestTopicsWithLocalAi"
            >
              <Sparkles class="h-4 w-4" /> Suggest with LocalAI
            </UButton>
          </div>
        </div>
        <div v-if="topicSuggestions.length || topicSuggestMessage" class="mb-4 space-y-2 rounded-md border border-default bg-slate-50/70 p-3 dark:bg-slate-800/40">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <p class="text-xs text-muted">{{ topicSuggestMessage }}</p>
            <UBadge :color="topicSuggestUsedLocalAi ? 'success' : 'neutral'" variant="soft" size="xs">
              {{ topicSuggestUsedLocalAi ? 'LocalAI' : 'Keyword context' }}
            </UBadge>
          </div>
          <div v-if="topicSuggestions.length" class="grid gap-2 md:grid-cols-2">
            <div
              v-for="item in topicSuggestions"
              :key="item.title"
              class="flex flex-col justify-between gap-2 rounded-md border border-default bg-default p-3 text-xs"
            >
              <div class="space-y-1">
                <p class="font-semibold text-slate-900 dark:text-slate-100">{{ item.title }}</p>
                <p v-if="item.focus_keyphrase" class="text-muted">Focus: {{ item.focus_keyphrase }}</p>
                <p v-if="item.secondary_keywords.length" class="text-muted">
                  Secondary: {{ item.secondary_keywords.join(', ') }}
                </p>
                <p v-if="item.angle" class="text-muted">{{ item.angle }}</p>
              </div>
              <div class="flex flex-wrap gap-1.5 pt-1">
                <UButton type="button" size="xs" color="neutral" variant="outline" @click="applySuggestedTopic(item)">
                  Use in form
                </UButton>
                <UButton type="button" size="xs" color="primary" :disabled="busy" @click="saveSuggestedTopic(item)">
                  Add topic
                </UButton>
              </div>
            </div>
          </div>
        </div>
        <form ref="topicForm" class="mb-4 grid gap-2 md:grid-cols-2" @submit.prevent="addTopic">
          <label class="space-y-1 text-sm">
            <span>Topic title</span>
            <UInput v-model="manualTitle" minlength="3" maxlength="500" required />
          </label>
          <label class="space-y-1 text-sm">
            <span>Primary focus keyphrase</span>
            <UInput v-model="manualKeyword" maxlength="255" />
          </label>
          <label class="space-y-1 text-sm">
            <span>Secondary keywords (comma-separated)</span>
            <UInput v-model="manualSecondaryKeywords" />
          </label>
          <label class="space-y-1 text-sm">
            <span>Content pillar or category</span>
            <UInput v-model="manualCategory" maxlength="150" />
          </label>
          <label class="space-y-1 text-sm">
            <span>{{ topicMedium ? 'Target publish date (Asia/Manila)' : 'Target publish date (optional)' }}</span>
            <UInput v-model="manualPublishAt" type="datetime-local" :required="Boolean(topicMedium && !editingTopic)" />
          </label>
          <label v-if="!editingTopic" class="space-y-1 text-sm">
            <span>Topic destination</span>
            <USelect v-model="topicMedium" class="block" :items="mediumChoices" />
          </label>
          <p v-else-if="topicMedium" class="self-end text-sm text-muted">
            {{ mediumName(topicMedium) }} · {{ mediumPostTypes[topicPostType] }}
          </p>
          <template v-if="topicMedium && !editingTopic">
            <label class="space-y-1 text-sm">
              <span>Topic post type</span>
              <USelect v-model="topicPostType" class="block" :items="postTypeChoices" />
            </label>
            <div v-if="topicPostType === 'backlink_post'" class="space-y-2 md:col-span-2">
              <div class="flex flex-wrap items-end gap-2">
                <label class="space-y-1 text-sm">
                  <span>Search approved targets</span>
                  <UInput v-model="targetSearch" class="block" placeholder="Title, URL, or keyword" @keydown.enter.prevent="searchApprovedTargets" />
                </label>
                <UButton size="sm" color="neutral" variant="outline" :loading="loadingTargets" @click="searchApprovedTargets">Search</UButton>
              </div>
              <label class="space-y-1 text-sm">
                <span>Approved target</span>
                <USelect v-model="topicTarget" class="block max-w-full" :items="[
                  { value: 0, label: 'Choose content with approved keywords' },
                  ...approvedTargets.map(entry => ({ value: entry.content_id, label: `${entry.title} · ${entry.focus_keyphrase}` })),
                ]" />
              </label>
              <p v-if="targetTotal > approvedTargets.length" class="text-xs text-muted">Search to narrow the approved targets.</p>
              <p v-else-if="!loadingTargets && !approvedTargets.length && !targetError" class="text-xs text-muted">No approved targets found.</p>
              <p v-if="targetError" role="alert" class="text-xs text-error">{{ targetError }}</p>
            </div>
            <label v-else class="space-y-1 text-sm">
              <span>Content source</span>
              <USelect v-model="topicSource" class="block" :items="[
                { value: 0, label: 'Choose an assigned source' },
                ...matchingSources.map(source => ({ value: source.id, label: source.name })),
              ]" />
            </label>
          </template>
          <UAlert v-if="topicError" class="md:col-span-2" color="error" :description="topicError" />
          <div class="flex gap-2 md:col-span-2">
            <UButton type="submit" :disabled="busy">
              <Save class="mr-1 h-4 w-4" /> {{ editingTopic ? 'Save topic changes' : 'Add topic' }}
            </UButton>
            <UButton
              v-if="editingTopic"
              type="button"
              color="neutral"
              variant="outline"
              :disabled="busy"
              @click="resetTopicForm"
            >
              Cancel edit
            </UButton>
          </div>
        </form>
        <div v-if="!topics.length" class="py-5 text-sm text-slate-500">No topics created yet.</div>
        <div v-else class="divide-y divide-slate-100 dark:divide-slate-800">
          <div v-for="topic in topics" :key="topic.id" class="flex flex-wrap items-center justify-between gap-3 py-3">
            <div>
              <p class="font-medium text-slate-900 dark:text-slate-100">{{ topic.title }}</p>
              <p class="text-xs text-slate-500">
                {{ topic.focus_keyphrase || 'No focus keyphrase' }}
                <span v-if="topic.content_category"> · {{ topic.content_category }}</span>
              </p>
              <p v-if="topic.medium_id && topic.post_type" class="text-xs text-muted">
                {{ mediumName(topic.medium_id) }} · {{ mediumPostTypes[topic.post_type] }}
                <span v-if="topic.content_source_id"> · {{ contentSources.find(source => source.id === topic.content_source_id)?.name ?? `Source #${topic.content_source_id}` }}</span>
                <a v-if="topic.post_type === 'backlink_post' && topic.target_url" :href="topic.target_url" target="_blank" rel="noopener noreferrer" class="ml-1 text-primary underline">Approved target</a>
              </p>
              <p v-if="topic.secondary_keywords_json.length" class="text-xs text-slate-500">
                {{ topic.secondary_keywords_json.join(', ') }}
              </p>
              <ul
                v-if="['needs_review', 'awaiting_source_update'].includes(topic.status) && topic.brief_json?.blog_generation_issues?.length"
                class="mt-2 list-disc space-y-1 pl-5 text-sm text-amber-800 dark:text-amber-300"
              >
                <li v-for="(issue, index) in topic.brief_json.blog_generation_issues" :key="index">{{ issue }}</li>
              </ul>
              <p v-if="topic.article_type === 'content_update'" class="text-xs text-slate-500">
                Existing content update
                <a
                  v-if="topic.target_url"
                  :href="topic.target_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="ml-1 underline"
                >
                  View target page
                </a>
              </p>
              <details v-if="topic.brief_json?.outline?.length" class="mt-2 text-xs">
                <summary class="cursor-pointer font-medium">Article brief</summary>
                <p class="mt-1 text-slate-500">
                  {{ [
                    topic.brief_json.audience,
                    topic.brief_json.tone,
                    topic.brief_json.target_word_count && `${topic.brief_json.target_word_count} words`,
                  ].filter(Boolean).join(' · ') }}
                </p>
                <ol class="list-decimal space-y-1 pl-5">
                  <li v-for="heading in topic.brief_json.outline" :key="heading">{{ heading }}</li>
                </ol>
              </details>
            </div>
            <div class="flex flex-wrap items-center gap-3">
              <span class="text-xs text-slate-500">
                {{ topic.target_publish_at ? formatDateTime(topic.target_publish_at) : 'Unscheduled' }}
              </span>
              <UButton
                v-if="topic.status === 'awaiting_source_update'"
                size="xs"
                color="warning"
                variant="soft"
                to="/content-sources"
              >Awaiting Source Update</UButton>
              <USelect
                v-else
                :model-value="topic.status"
                :items="topicStatusOptions(topic.status)"
                :disabled="busy"
                aria-label="Topic approval status"
                class="w-40"
                @update:model-value="updateTopicStatus(topic, $event)"
              />
              <UButton
                v-if="topic.status === 'awaiting_source_update' && topic.post_type === 'random_post'"
                size="xs"
                color="neutral"
                variant="outline"
                :disabled="busy"
                @click="updateTopicStatus(topic, 'planned')"
              >Recheck match</UButton>
              <UButton size="xs" color="neutral" variant="outline" :disabled="busy" @click="editTopic(topic)">
                Edit topic
              </UButton>
              <UButton
                v-if="topic.status === 'needs_review' || (topic.status === 'awaiting_source_update' && topic.post_type !== 'random_post')"
                size="xs"
                color="primary"
                variant="soft"
                :disabled="busy"
                @click="openArticleReview(topic)"
              >
                Review article
              </UButton>
              <UButton
                v-if="approvableTopicStates.has(topic.status)"
                size="xs"
                color="success"
                :disabled="busy"
                @click="updateTopicStatus(topic, 'approved')"
              >
                Approve topic
              </UButton>
              <UButton
                v-if="topic.status === 'approved'"
                size="xs"
                color="primary"
                variant="soft"
                :disabled="busy"
                @click="generateBrief(topic)"
              >
                {{ topic.brief_json?.outline?.length ? 'Refresh brief' : 'Generate brief' }}
              </UButton>
              <UButton
                v-if="topic.status !== 'published'"
                size="xs"
                color="error"
                variant="outline"
                :disabled="busy"
                @click="removeTopic(topic)"
              >
                Remove
              </UButton>
            </div>
          </div>
        </div>
        <UPagination
          v-if="topicTotal > topicPageSize"
          class="mt-3"
          :page="topicPage"
          :total="topicTotal"
          :items-per-page="topicPageSize"
          :disabled="busy"
          @update:page="changeTopicPage"
        />
      </section>
      <section class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <h2 class="mb-3 font-semibold text-slate-900 dark:text-slate-100">Editorial plans</h2>
        <p v-if="!plans.length" class="text-sm text-slate-500">No plans created for this website yet.</p>
        <ul v-else class="divide-y divide-slate-100 dark:divide-slate-800">
          <li v-for="plan in plans" :key="plan.id" class="flex flex-wrap justify-between gap-2 py-2 text-sm">
            <span class="font-medium">{{ plan.title }}</span>
            <span class="text-slate-500">
              {{ plan.plan_type }}<template v-if="plan.medium_id && plan.post_type"> · {{ mediumName(plan.medium_id) }} · {{ mediumPostTypes[plan.post_type] }}</template> · {{ formatDateTime(plan.starts_at) }} – {{ formatDateTime(plan.ends_at) }} · {{ plan.status }}
            </span>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>
