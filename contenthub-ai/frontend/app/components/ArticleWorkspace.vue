<script setup lang="ts">
import {
  AlertTriangle,
  ArrowLeft,
  Ban,
  Bold,
  Check,
  CheckCircle2,
  Code,
  Code2,
  Eye,
  Heading1,
  Heading2,
  Heading3,
  Heading4,
  Image as ImageIcon,
  Italic,
  Link2,
  List,
  ListOrdered,
  Minus,
  Pilcrow,
  Plus,
  Quote,
  Redo2,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Send,
  Sparkles,
  Strikethrough,
  Trash2,
  Undo2,
  Unlink,
} from 'lucide-vue-next'
import { EditorContent, useEditor } from '@tiptap/vue-3'
import { useBlogTopics, type BlogTopic } from '~/composables/useBlogTopics'
import {
  analyzeArticleStructure,
  articleEditorExtensions,
  canRegenerateArticle,
  canRetrySourceGeneration,
  hasArticleBody,
  hydrateArticleEditor,
  isSafeArticleImageUrl,
  isSafeHttpUrl,
  serializeArticleBody,
} from '~/utils/articleEditor'
import {
  articleRouteForScope,
  buildSelectablePostingMediums,
  canUseEditorialArticleAiImages,
  filterPublishingProfilesForArticle,
  resolveArticleScopeFromEntity,
  type ArticleScope,
} from '~/utils/articleScope'
import { BannedWordHighlights, highlightBannedWords } from '~/utils/bannedWordHighlights'
import {
  extractErrorMessage,
  formatDateTime,
  humanizeCategory,
  manilaDateTimeToUtc,
  utcToManilaDateTimeInput,
} from '~/utils/format'
import type {
  ApprovedKeywordMapEntry,
  BannedWordViolation,
  KeywordMapListResponse,
  KeywordUsageCheckResponse,
  MediaAsset,
} from '~/types/api'
import type { WeeklyBlogArticle } from '~/types/blogGeneration'
import type { Medium } from '~/types/mediums'

const props = defineProps<{
  scope: ArticleScope
}>()

const isWebsiteScope = computed(() => props.scope === 'website')
const isMediumScope = computed(() => props.scope === 'medium')

type EndingSection = 'cta' | 'faqs' | 'conclusion' | 'final_thoughts'

const endingSections: { label: string; value: EndingSection }[] = [
  { label: 'CTA', value: 'cta' },
  { label: 'FAQs', value: 'faqs' },
  { label: 'Conclusion', value: 'conclusion' },
  { label: 'Final Thoughts', value: 'final_thoughts' },
]

interface Article {
  id: number
  website_id: number
  featured_media_id: number | null
  featured_image_url?: string | null
  topic_id: number
  topic_target_publish_at?: string | null
  medium_id?: number | null
  article_scope?: ArticleScope
  article_type?: string
  title: string
  slug: string
  focus_keyphrase: string
  secondary_keywords_json: string[]
  seo_title: string
  meta_description: string
  body_html: string
  body_markdown: string
  status: string
  blog_planner: boolean
  website_blog?: WeeklyBlogArticle | null
  generation_ending_section: EndingSection | null
  generation_issues: string[]
  generation_missing_information: string[]
  banned_word_violations?: BannedWordViolation[]
}

interface ValidationResult {
  score: number
  score_disclaimer: string
  checks: Array<{ name: string; status: string; message: string }>
  word_count: number
  generation_issues?: string[]
  banned_word_violations?: BannedWordViolation[]
}

interface ArticleSource {
  id: number
  source_url: string | null
  title: string
  publisher: string | null
  reference_notes: string | null
  retrieved_at: string | null
}

interface ArticleLink {
  id: number
  target_url: string
  anchor_text: string
  status: string
}

interface ArticleGenerationJob {
  id: number
  job_type: string
  status: string
  force_regenerate?: boolean
  error_message: string | null
  defer_reason: string | null
  next_retry_at: string | null
  result_summary: {
    article_id?: number; progress?: number; stage?: string; gemini_requests?: number
    banned_word_violations?: BannedWordViolation[]
    force_regenerate?: boolean
  } | null
}

type CmsPlatform = 'wordpress' | 'wordpress_com' | 'blogger' | 'telegraph'
const cmsOptions: { label: string; value: CmsPlatform }[] = [
  { label: 'WordPress', value: 'wordpress' },
  { label: 'WordPress.com', value: 'wordpress_com' },
  { label: 'Blogger', value: 'blogger' },
  { label: 'Telegraph', value: 'telegraph' },
]

interface ArticlePublishingProfile {
  id: number
  platform: CmsPlatform
  medium_id: number | null
  settings_json: {
    author?: number; categories?: number[]; tags?: number[]; labels?: string[]
    short_name?: string; author_name?: string; author_url?: string
  }
  name: string
  destination_url: string | null
  api_url: string | null
  account_id: string | null
  has_credentials: boolean
  enabled: boolean
  auto_publish_enabled?: boolean
  connection_status: string
}

interface EditorialArticleImageResponse {
  media: MediaAsset
  public_url: string
  featured_media_id: number | null
  target: 'featured' | 'inline'
}

interface ArticlePublicationJob {
  id: number
  profile_id?: number
  status: string
  requested_status?: string
  available_at?: string | null
  error_message: string | null
  result_json: {
    article_id?: number
    published_url?: string | null
    stage?: string | null
    scheduled_at?: string | null
  } | null
}

const route = useRoute()
const router = useRouter()
const { request } = useApiClient()
const uiStore = useUiStore()
const toast = useToast()
const mediumApi = useMediumsApi()
const wordpressComApi = useWordPressComApi()
const allEditorialMediums = ref<Medium[]>([])
const activeMediumFilter = ref<number>(0)
const {
  topics, topicView, topicPage, topicPageSize, topicTotal, topicsLoading, topicsError,
  loadTopics, syncTopicArticle, articleIdForTopic,
} = useBlogTopics(props.scope, activeMediumFilter)
const mediumById = computed(() => new Map(allEditorialMediums.value.map(item => [item.id, item])))
const mediumFilterItems = computed(() => [
  { label: 'All editorial mediums', value: 0 },
  ...allEditorialMediums.value.map(item => ({
    label: `${item.account_name} · ${item.platform_name}`,
    value: item.id,
  })),
])
function mediumLabel(mediumId: number | null | undefined): string {
  if (!mediumId) return ''
  const found = mediumById.value.get(mediumId)
  if (found) return `${found.account_name} · ${found.platform_name}`
  return `Medium #${mediumId}`
}
const mediumSettingsOpen = ref(
  isMediumScope.value
    ? Boolean(route.query.medium_id || route.query.publishing_profiles)
    : Boolean(route.query.publishing_profiles),
)
const profileMediumId = ref(0)
const blogOptions = ref<{ id: string; name: string; url: string }[]>([])
const bloggerBlog = ref('')
const cmsActionBusy = ref(false)
const telegraphConfirm = ref(false)
const telegraphTarget = ref<ArticlePublishingProfile | null>(null)
// Only site-specific tools use the global selector. An open article owns its site context.
const websiteId = computed(() => {
  const routeSite = Number(route.query.website_id)
  const site = Number.isSafeInteger(routeSite) && routeSite > 0 ? routeSite : null
  if (site && (route.query.id || route.query.medium_id || route.query.publishing_profiles)) return site
  return uiStore.selectedWebsiteId ?? site
})
const editorialMediums = computed(() => allEditorialMediums.value.filter(medium =>
  websiteId.value && medium.assigned_website_ids.includes(websiteId.value),
))
const selectedArticle = ref<Article | null>(null)
const validation = ref<ValidationResult | null>(null)
const validatedSnapshot = ref('')
const revisions = ref<Array<{ id: number; revision_number: number; created_at: string; change_note: string | null }>>([])
interface ArticlePublicationRecordItem {
  id: number
  article_id: number
  medium_id: number | null
  profile_id: number | null
  job_id: number | null
  platform: string
  wordpress_site_id: string | null
  external_id: string | null
  published_url: string | null
  publication_type: string | null
  status: string
  api_verified: boolean
  administrator_reported: boolean
  scheduled_at: string | null
  published_at: string | null
  retry_count: number
  error_message: string | null
  response_json?: {
    id?: string
    status?: string
    link?: string | null
    metadata_warnings?: string[]
  }
}

const publications = ref<ArticlePublicationRecordItem[]>([])
const reconcilingRecordId = ref<number | null>(null)
const sources = ref<ArticleSource[]>([])
const links = ref<ArticleLink[]>([])
const approvedInternalTargets = ref<ApprovedKeywordMapEntry[]>([])
const loadingInternalTargets = ref(false)
// Keyword usage checker (both inline for the active article's focus keyphrase and quick sidebar lookup)
const articleKeywordUsage = ref<KeywordUsageCheckResponse | null>(null)
const articleKeywordChecking = ref(false)
const articleKeywordCheckError = ref('')
let articleKeywordCheckTimer: ReturnType<typeof setTimeout> | null = null
let articleKeywordCheckSeq = 0

const quickKeywordQuery = ref('')
const quickKeywordUsage = ref<KeywordUsageCheckResponse | null>(null)
const quickKeywordChecking = ref(false)
const quickKeywordError = ref('')
let quickKeywordCheckSeq = 0

async function runArticleKeywordCheck(immediate = false) {
  if (articleKeywordCheckTimer) {
    clearTimeout(articleKeywordCheckTimer)
    articleKeywordCheckTimer = null
  }
  if (!isWebsiteScope.value) {
    articleKeywordUsage.value = null
    articleKeywordCheckError.value = ''
    articleKeywordChecking.value = false
    return
  }
  const siteId = websiteId.value
  const art = selectedArticle.value
  const kw = art?.focus_keyphrase?.trim() || ''
  if (!siteId || !art || !kw) {
    articleKeywordUsage.value = null
    articleKeywordCheckError.value = ''
    articleKeywordChecking.value = false
    return
  }

  const execute = async () => {
    const seq = ++articleKeywordCheckSeq
    articleKeywordChecking.value = true
    articleKeywordCheckError.value = ''
    try {
      const res = await request<KeywordUsageCheckResponse>(
        `/api/v1/editorial/websites/${siteId}/keyword-usage`,
        {
          query: {
            keyword: kw,
            exclude_article_id: art.id,
            exclude_topic_id: art.topic_id || undefined,
            scope: 'website',
          },
        },
      )
      if (seq === articleKeywordCheckSeq) {
        articleKeywordUsage.value = res
      }
    }
    catch (err) {
      if (seq === articleKeywordCheckSeq) {
        articleKeywordUsage.value = null
        articleKeywordCheckError.value = extractErrorMessage(err, 'Could not check keyword usage.')
      }
    }
    finally {
      if (seq === articleKeywordCheckSeq) {
        articleKeywordChecking.value = false
      }
    }
  }

  if (immediate) {
    await execute()
  }
  else {
    articleKeywordCheckTimer = setTimeout(() => {
      void execute()
    }, 320)
  }
}

async function runQuickKeywordCheck() {
  if (!isWebsiteScope.value) {
    quickKeywordUsage.value = null
    quickKeywordError.value = ''
    return
  }
  const siteId = websiteId.value
  const kw = quickKeywordQuery.value.trim()
  quickKeywordError.value = ''
  if (!siteId || !kw) {
    quickKeywordUsage.value = null
    return
  }
  const seq = ++quickKeywordCheckSeq
  quickKeywordChecking.value = true
  try {
    const res = await request<KeywordUsageCheckResponse>(
      `/api/v1/editorial/websites/${siteId}/keyword-usage`,
      { query: { keyword: kw, scope: 'website' } },
    )
    if (seq === quickKeywordCheckSeq) {
      quickKeywordUsage.value = res
    }
  }
  catch (err) {
    if (seq === quickKeywordCheckSeq) {
      quickKeywordUsage.value = null
      quickKeywordError.value = extractErrorMessage(err, 'Could not check keyword.')
    }
  }
  finally {
    if (seq === quickKeywordCheckSeq) {
      quickKeywordChecking.value = false
    }
  }
}
const editorMode = ref<'visual' | 'html'>('visual')
const linkModalOpen = ref(false)
const linkUrlInput = ref('')
const linkTextInput = ref('')
const linkSearchQuery = ref('')
const imageModalOpen = ref(false)
const imageUrlInput = ref('')
const imageAltInput = ref('')
const imageLinkInput = ref('')
const editingSelectedImage = ref(false)
const publishedUrl = ref('')
const sourceUrl = ref('')
const sourceNotes = ref('')
const loading = ref(false)
const saving = ref(false)
const draftSaving = ref(false)
const articleLoading = ref(false)
const saveError = ref('')
const savedSnapshot = ref('')
let autosaveTimer: ReturnType<typeof setTimeout> | null = null
let articleVersion = 0
let loadVersion = 0
const errorMessage = ref('')
const generationJob = ref<ArticleGenerationJob | null>(null)
const generationEndingSection = ref<EndingSection>('conclusion')
const fixWithAiOpen = ref(false)
const regenerateConfirmOpen = ref(false)
const generationLinksSaving = ref(false)
let generationPoll: ReturnType<typeof setInterval> | null = null
let generationPollBusy = false
const publishingProfiles = ref<ArticlePublishingProfile[]>([])
const editingProfileId = ref<number | undefined>()
const publishProfileId = ref<number | undefined>()
const profilePlatform = ref<CmsPlatform>('wordpress')
const profileMedium = computed(() => editorialMediums.value.find(item => item.id === profileMediumId.value))
const cmsPlatformChoices = computed(() => {
  if (isWebsiteScope.value) {
    return cmsOptions.filter(option => option.value === 'wordpress' || option.value === 'blogger')
  }
  return profileMedium.value
    ? cmsOptions.filter(option => option.value === profileMedium.value?.platform_key)
    : []
})
const selectedArticleMediumId = computed(() => selectedArticle.value?.medium_id ?? null)
const availablePublishProfiles = computed(() =>
  filterPublishingProfilesForArticle(
    publishingProfiles.value,
    props.scope,
    selectedArticleMediumId.value,
  ),
)
const selectablePostingMediumItems = computed(() =>
  buildSelectablePostingMediums(
    editorialMediums.value.length ? editorialMediums.value : allEditorialMediums.value,
    publishingProfiles.value,
  ),
)
const selectedPostingMediumId = ref<number | undefined>()
const reassigningMedium = ref(false)
watch(
  [selectedArticleMediumId, availablePublishProfiles, selectablePostingMediumItems],
  ([articleMedId, profiles, mediumItems]) => {
    if (!isMediumScope.value || profiles.length > 0) return
    if (
      selectedPostingMediumId.value != null
      && mediumItems.some(item => item.value === selectedPostingMediumId.value)
    ) {
      return
    }
    const readyOption = mediumItems.find(item => item.ready)
    const currentOption = articleMedId != null
      ? mediumItems.find(item => item.value === articleMedId)
      : undefined
    selectedPostingMediumId.value = readyOption?.value ?? currentOption?.value ?? mediumItems[0]?.value
  },
  { immediate: true },
)
const publishPlatform = computed(() => publishingProfiles.value.find(profile => profile.id === publishProfileId.value)?.platform)
const publishProfile = computed(() => publishingProfiles.value.find(profile => profile.id === publishProfileId.value))
const wordpressAuthor = ref('')
const wordpressCategories = ref('')
const wordpressTags = ref('')
const bloggerLabels = ref('')
const telegraphShortName = ref('')
const telegraphAuthor = ref('')
const telegraphAuthorUrl = ref('')
const telegraphAccessToken = ref('')
const telegraphAutoPublish = ref(false)
const profileName = ref('')
const profileDestinationUrl = ref('')
const profileApiUrl = ref('')
const profileAccountId = ref('')
const wordpressUsername = ref('')
const wordpressApplicationPassword = ref('')
const bloggerClientId = ref('')
const bloggerClientSecret = ref('')
const bloggerRefreshToken = ref('')
const publicationJob = ref<ArticlePublicationJob | null>(null)
let publicationPoll: ReturnType<typeof setTimeout> | null = null
let publicationPollBusy = false

function normalizeUtcIso(value: string | null | undefined): string | null {
  if (!value) return null
  const normalized = value.includes('T') ? value : value.replace(' ', 'T')
  return /(?:Z|[+-]\d{2}:\d{2})$/i.test(normalized) ? normalized : `${normalized}Z`
}

function scheduledPublicationAt(job: ArticlePublicationJob | null): string | null {
  if (!job) return null
  return normalizeUtcIso(job.result_json?.scheduled_at || job.available_at || null)
}

function isScheduledPublicationJob(job: ArticlePublicationJob | null): boolean {
  if (!job || job.status !== 'queued') return false
  if (job.result_json?.stage === 'scheduled') return true
  const scheduled = scheduledPublicationAt(job)
  return Boolean(scheduled && Date.parse(scheduled) > Date.now())
}

const activePublicationForSelectedProfile = computed(() => {
  const job = publicationJob.value
  if (!job || !['queued', 'processing'].includes(job.status)) return false
  return !job.profile_id || job.profile_id === publishProfileId.value
})
const requestedPublishStatus = ref<'draft' | 'publish' | 'schedule'>('draft')
const scheduledPublishAt = ref('')
const wordpressFeaturedImage = ref<{ id: number; mediumId: number; url: string | null } | null>(null)
const uploadingWordPressImage = ref(false)
const postingImagePrompt = ref('')
const generatingPostingImage = ref(false)
const inlineImagePrompt = ref('')
const generatingInlineImage = ref(false)
const canUseEditorialAiImages = computed(() =>
  canUseEditorialArticleAiImages({
    scope: props.scope,
    article: selectedArticle.value,
    articleMediumId: selectedArticleMediumId.value,
    editorialMediumIds: editorialMediums.value.map(item => item.id),
  }),
)
const articleFeaturedImageUrl = computed(() => {
  const article = selectedArticle.value
  if (!article) return null
  if (article.featured_image_url) return article.featured_image_url
  if (article.featured_media_id != null) return `/api/v1/media/${article.featured_media_id}/file`
  return null
})

function syncEditorContent() {
  if (editor.value && selectedArticle.value) hydrateArticleEditor(editor.value, selectedArticle.value)
}

const editor = useEditor({
  extensions: [...articleEditorExtensions, BannedWordHighlights],
  content: '',
  onUpdate: ({ editor: currentEditor }) => {
    if (selectedArticle.value) {
      selectedArticle.value.body_html = serializeArticleBody(currentEditor)
      selectedArticle.value.body_markdown = ''
    }
  },
})
const generationActive = computed(() =>
  !!generationJob.value && ['queued', 'processing', 'deferred'].includes(generationJob.value.status),
)
const generationStatuses: Record<string, string> = {
  queued: 'Queued',
  processing: 'Generating',
  completed: 'Completed',
  deferred: 'Deferred',
  partially_completed: 'Failed',
  failed: 'Failed',
  cancelled: 'Cancelled',
}
const needsGenerationReview = computed(() => selectedArticle.value?.status === 'needs_review')
const websiteBlog = computed(() => selectedArticle.value?.website_blog)
const awaitingSourceUpdate = computed(() => selectedArticle.value?.status === 'awaiting_source_update'
  || websiteBlog.value?.status === 'awaiting_source_update')
const showSourceRetry = computed(() => canRetrySourceGeneration(selectedArticle.value))
const websiteBlogTime = ref('')
const websiteBlogApprovalOpen = ref(false)
const websiteBlogRescheduleOpen = ref(false)
const websiteBlogPreviewOpen = ref(false)
const websiteBlogPreview = computed(() => {
  const body = selectedArticle.value?.body_html || ''
  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src https: http: data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <style>body{font:16px/1.6 system-ui,sans-serif;margin:1.5rem;overflow-wrap:anywhere}img{max-width:100%;height:auto}</style>
    </head><body>${body}</body></html>`
})
const websiteBlogRemoval = ref<'reject' | 'cancel' | null>(null)
const websiteBlogRemovalOpen = computed({
  get: () => Boolean(websiteBlogRemoval.value),
  set: (value: boolean) => { if (!value) websiteBlogRemoval.value = null },
})
const editorialRejectOpen = ref(false)
const showRegenerateButton = computed(() => canRegenerateArticle(selectedArticle.value)
  && (!websiteBlog.value || ['draft', 'pending_review', 'needs_review'].includes(selectedArticle.value?.status ?? '')))
const generationStatusLabel = computed(() => {
  if (!generationJob.value) return ''
  if (needsGenerationReview.value && !generationActive.value) return 'Needs Review'
  if (
    generationJob.value.status === 'deferred'
    && /queued|concurrent ai/i.test(generationJob.value.defer_reason || '')
  ) {
    return 'Queued'
  }
  return generationStatuses[generationJob.value.status] ?? generationJob.value.status
})
const generationStatusMessage = computed(() => generationJob.value?.error_message
  || generationJob.value?.defer_reason
  || (generationActive.value ? `${generationJob.value?.result_summary?.progress ?? 0}%` : undefined))
const canRetryGeneration = computed(() => {
  const job = generationJob.value
  if (!job || needsGenerationReview.value || awaitingSourceUpdate.value) return false
  if (selectedArticle.value?.blog_planner) {
    return ['cancelled', 'failed'].includes(job.status) && !job.result_summary?.gemini_requests
  }
  return ['failed', 'partially_completed', 'cancelled', 'deferred'].includes(job.status)
})
const draftSnapshot = computed(() => selectedArticle.value ? JSON.stringify(selectedArticle.value) : '')
const draftDirty = computed(() => !!selectedArticle.value && draftSnapshot.value !== savedSnapshot.value)
const liveGenerationIssues = computed(() => validatedSnapshot.value === draftSnapshot.value
  ? validation.value?.generation_issues
  : undefined)
const generationIssues = computed(() => liveGenerationIssues.value ?? selectedArticle.value?.generation_issues ?? [])
const currentValidationPassed = computed(() => liveGenerationIssues.value?.length === 0)
const liveBannedWordViolations = computed(() => validatedSnapshot.value === draftSnapshot.value
  ? validation.value?.banned_word_violations
  : undefined)
const bannedWordViolations = computed(() => liveBannedWordViolations.value ?? selectedArticle.value?.banned_word_violations ?? [])
const bannedWordSections = computed(() => new Set(bannedWordViolations.value.map(item => item.section.toLowerCase())))
const titleHasBannedWords = computed(() => ['blog title', 'article title'].some(title => bannedWordSections.value.has(title)))

watch([editor, selectedArticle, bannedWordViolations, draftDirty], ([instance, , violations, dirty]) => {
  if (instance && !instance.isDestroyed) highlightBannedWords(instance, dirty ? [] : violations)
}, { flush: 'post' })

const editorLocked = computed(() => saving.value || generationActive.value || articleLoading.value
  || generationLinksSaving.value || Boolean(websiteBlog.value && (
    ['published', 'cancelled'].includes(websiteBlog.value.status)
    || ['processing', 'verification_required'].includes(publicationJob.value?.status ?? '')
  )))
watch([editor, editorLocked], ([instance, locked]) => {
  instance?.setEditable(!locked, false)
}, { immediate: true })

const selectedWebsiteDomain = computed(() =>
  uiStore.websitesCatalog.find(site => site.id === websiteId.value)?.domain ?? null,
)
const selectedWebsiteName = computed(() =>
  uiStore.websitesCatalog.find(site => site.id === websiteId.value)?.name
  ?? topics.value.find(item => item.website_id === websiteId.value)?.website_name
  ?? `Website #${websiteId.value}`,
)
const articleStructure = computed(() =>
  analyzeArticleStructure(selectedArticle.value?.body_html || '', selectedWebsiteDomain.value),
)
const filteredInternalTargets = computed(() => {
  const q = linkSearchQuery.value.trim().toLowerCase()
  if (!q) return approvedInternalTargets.value
  return approvedInternalTargets.value.filter(entry =>
    `${entry.title} ${entry.focus_keyphrase} ${entry.canonical_url} ${entry.content_type}`
      .toLowerCase()
      .includes(q),
  )
})

function setEditorMode(mode: 'visual' | 'html') {
  if (editorMode.value === mode) return
  editorMode.value = mode
  if (mode === 'visual') {
    nextTick(() => syncEditorContent())
  }
}

async function loadApprovedInternalTargets(siteId: number) {
  loadingInternalTargets.value = true
  try {
    const res = await request<KeywordMapListResponse>('/api/v1/content-approvals/keyword-map', {
      query: {
        website_id: siteId,
        approved_only: true,
        exclude_backlink_excluded: true,
        page: 1,
        page_size: 100,
      },
    })
    if (websiteId.value === siteId) approvedInternalTargets.value = res.items
  }
  catch {
    if (websiteId.value === siteId) approvedInternalTargets.value = []
  }
  finally {
    loadingInternalTargets.value = false
  }
}

function setArticle(article: Article) {
  if (selectedArticle.value?.id !== article.id) {
    generationEndingSection.value = article.generation_ending_section ?? 'conclusion'
    fixWithAiOpen.value = false
    editorMode.value = 'visual'
    websiteBlogApprovalOpen.value = false
    websiteBlogRescheduleOpen.value = false
    websiteBlogPreviewOpen.value = false
    websiteBlogRemoval.value = null
    wordpressFeaturedImage.value = null
    postingImagePrompt.value = ''
    inlineImagePrompt.value = ''
  }
  if (article.website_blog) {
    websiteBlogTime.value = utcToManilaDateTimeInput(
      article.website_blog.scheduled_at || article.website_blog.planned_at,
    )
  }
  savedSnapshot.value = JSON.stringify(article)
  selectedArticle.value = article
  saveError.value = ''
  syncEditorContent()
}

function confirmArticleChange() {
  if (draftSaving.value || generationLinksSaving.value) return false
  return !draftDirty.value || window.confirm('Leave without saving the current article changes?')
}

function clearArticle() {
  articleVersion++
  articleLoading.value = false
  clearAutosave()
  stopGenerationPolling()
  stopPublicationPolling()
  selectedArticle.value = null
  generationJob.value = null
  publicationJob.value = null
  fixWithAiOpen.value = false
  wordpressFeaturedImage.value = null
  postingImagePrompt.value = ''
  inlineImagePrompt.value = ''
  savedSnapshot.value = ''
  saveError.value = ''
}

function clearAutosave() {
  if (autosaveTimer) clearTimeout(autosaveTimer)
  autosaveTimer = null
}

function scheduleAutosave() {
  clearAutosave()
  if (draftDirty.value && !draftSaving.value && !editorLocked.value) {
    autosaveTimer = setTimeout(() => void saveArticle(false), 1200)
  }
}

watch(draftSnapshot, scheduleAutosave)
watch(editorLocked, scheduleAutosave)

function warnBeforeUnload(event: BeforeUnloadEvent) {
  if (draftDirty.value || draftSaving.value || generationLinksSaving.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}

onBeforeRouteLeave(() => confirmArticleChange())

async function loadEditor() {
  const version = ++loadVersion
  const siteId = websiteId.value
  errorMessage.value = ''
  if (!siteId) {
    loading.value = false
    publishingProfiles.value = []
    clearArticle()
    return
  }
  loading.value = true
  try {
    const profiles = await request<ArticlePublishingProfile[]>(
      `/api/v1/editorial/websites/${siteId}/publishing-profiles?scope=${props.scope}`,
    )
    if (version !== loadVersion) return
    publishingProfiles.value = profiles
    const scopedEnabled = availablePublishProfiles.value
    if (!scopedEnabled.some(profile => profile.id === publishProfileId.value)) {
      publishProfileId.value = scopedEnabled[0]?.id
    }
    const articleId = selectedArticle.value?.id || Number(route.query.id)
    const routeSite = Number(route.query.website_id)
    if (!draftDirty.value && Number.isSafeInteger(articleId) && articleId > 0
      && (!routeSite || routeSite === siteId)) {
      await selectArticle(articleId)
    }
  }
  catch (error) {
    if (version === loadVersion) errorMessage.value = extractErrorMessage(error, 'Could not load articles.')
  }
  finally {
    if (version === loadVersion) loading.value = false
  }
}

async function openTopic(topic: BlogTopic) {
  if (saving.value || articleLoading.value || topic.article_id === selectedArticle.value?.id
    || !confirmArticleChange()) return
  clearAutosave()
  saving.value = true
  try {
    const id = await articleIdForTopic(topic)
    if (!id) return
    if (topic.website_id === websiteId.value) {
      await selectArticle(id)
    }
    else {
      clearArticle()
      // The site watcher loads the owner's profiles before opening the article.
      await router.replace({ query: { website_id: String(topic.website_id), id: String(id) } })
    }
  }
  catch (error) {
    toast.add({
      title: 'Could not open article',
      description: extractErrorMessage(error, 'The article could not be loaded.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function selectArticle(articleId: number) {
  const siteId = websiteId.value
  if (!siteId) return
  const version = ++articleVersion
  const articleRoot = `/api/v1/editorial/websites/${siteId}/articles/${articleId}`
  articleLoading.value = true
  let article: Article
  try {
    article = await request<Article>(articleRoot)
  }
  finally {
    if (version === articleVersion) articleLoading.value = false
  }
  if (version !== articleVersion || siteId !== websiteId.value) return
  const actualScope = resolveArticleScopeFromEntity(article)
  if (actualScope !== props.scope) {
    await router.replace({
      path: articleRouteForScope(actualScope),
      query: { ...route.query, website_id: String(siteId), id: String(article.id) },
    })
    return
  }
  stopGenerationPolling()
  stopPublicationPolling()
  fixWithAiOpen.value = false
  regenerateConfirmOpen.value = false
  generationJob.value = null
  publicationJob.value = null
  setArticle(article)
  syncTopicArticle(article)
  if (route.query.id !== String(article.id) || route.query.website_id !== String(siteId)) {
    void router.replace({ query: { ...route.query, id: String(article.id), website_id: String(siteId) } })
  }
  validation.value = null
  validatedSnapshot.value = ''
  revisions.value = []
  publications.value = []
  sources.value = []
  links.value = []
  const loads = await Promise.allSettled([
    request<typeof revisions.value>(`${articleRoot}/revisions`),
    request<typeof publications.value>(`${articleRoot}/publications`),
    request<ArticleSource[]>(`${articleRoot}/sources`),
    request<ArticleLink[]>(`${articleRoot}/links`),
    loadArticleGenerationJob(article.id),
    loadArticlePublicationJob(article.id),
  ] as const)
  if (version !== articleVersion) return
  const [loadedRevisions, loadedPublications, loadedSources, loadedLinks] = loads
  if (loadedRevisions.status === 'fulfilled') revisions.value = loadedRevisions.value
  if (loadedPublications.status === 'fulfilled') publications.value = loadedPublications.value
  if (loadedSources.status === 'fulfilled') sources.value = loadedSources.value
  if (loadedLinks.status === 'fulfilled') links.value = loadedLinks.value
  const matchingProfiles = filterPublishingProfilesForArticle(
    publishingProfiles.value,
    props.scope,
    article.medium_id,
  )
  const matchingProfile = matchingProfiles[0]
  publishProfileId.value = matchingProfile?.id
  if (matchingProfile?.platform === 'wordpress_com' && article.topic_target_publish_at) {
    const manilaInput = utcToManilaDateTimeInput(article.topic_target_publish_at)
    const targetUtc = manilaInput ? manilaDateTimeToUtc(manilaInput) : null
    if (manilaInput && targetUtc && Date.parse(targetUtc) > Date.now()) {
      requestedPublishStatus.value = 'schedule'
      scheduledPublishAt.value = manilaInput
    }
  }
  const failure = loads.find(result => result.status === 'rejected')
  if (failure?.status === 'rejected') {
    toast.add({
      title: 'Some article details could not be loaded',
      description: extractErrorMessage(failure.reason, 'Refresh to try again.'),
      color: 'error',
    })
  }
}

function stopGenerationPolling() {
  if (generationPoll) clearInterval(generationPoll)
  generationPoll = null
}

function stopPublicationPolling() {
  if (publicationPoll) clearTimeout(publicationPoll)
  publicationPoll = null
}

async function loadArticleGenerationJob(articleId: number) {
  if (!websiteId.value) return
  const version = articleVersion
  const job = await request<ArticleGenerationJob | null>(
    `/api/v1/editorial/websites/${websiteId.value}/articles/${articleId}/generation`,
  )
  if (version !== articleVersion) return
  generationJob.value = job
  if (job && generationActive.value) startGenerationPolling(job.id)
  else stopGenerationPolling()
}

function startGenerationPolling(jobId: number) {
  stopGenerationPolling()
  void pollGenerationJob(jobId)
  generationPoll = setInterval(() => void pollGenerationJob(jobId), 3000)
}

async function pollGenerationJob(jobId: number) {
  if (generationPollBusy) return
  generationPollBusy = true
  const version = articleVersion
  try {
    const job = await request<ArticleGenerationJob>(`/api/v1/ai/jobs/${jobId}`)
    if (version !== articleVersion || generationJob.value?.id !== jobId) return
    generationJob.value = job
    if (['completed', 'partially_completed', 'failed', 'cancelled'].includes(job.status)) {
      stopGenerationPolling()
      const article = selectedArticle.value
      if (article && !draftDirty.value && (article.blog_planner || article.website_blog || job.status === 'completed'
        || job.result_summary?.banned_word_violations?.length)) {
        await selectArticle(article.id)
      }
      if (selectedArticle.value?.id !== article?.id || websiteId.value !== article?.website_id) return
      if (awaitingSourceUpdate.value) {
        toast.add({ title: 'Awaiting Source Update', description: websiteBlog.value?.error_message || job.error_message || undefined, color: 'warning' })
      }
      else if (needsGenerationReview.value) {
        toast.add({ title: 'Article needs review', color: 'warning' })
      }
      else if (job.status === 'completed') {
        toast.add({
          title: job.force_regenerate ? 'Article regenerated' : 'Article draft generated',
          color: 'success',
        })
      }
      else if (job.status !== 'cancelled') {
        toast.add({
          title: 'Article generation did not complete',
          description: job.error_message || `Job status: ${job.status}`,
          color: 'error',
        })
      }
    }
  }
  catch (error) {
    if (version !== articleVersion) return
    toast.add({
      title: 'Could not track article generation',
      description: extractErrorMessage(error, 'The background job is still running.'),
      color: 'error',
    })
  }
  finally {
    generationPollBusy = false
  }
}

async function generateArticle(action: 'generate' | 'regenerate' | 'fix-with-ai' = 'generate') {
  const initialArticle = selectedArticle.value
  const fixing = action === 'fix-with-ai'
  const regenerating = action === 'regenerate'
  if (!initialArticle || editorLocked.value || draftSaving.value) return
  if (!regenerating && draftDirty.value) return
  const version = articleVersion
  if (regenerating && draftDirty.value) {
    if (!await saveArticle(false)) return
    if (version !== articleVersion) return
  }
  const article = selectedArticle.value
  if (!article) return
  const endpointAction = fixing ? 'fix-with-ai' : 'generate'
  const body: Record<string, unknown> = {}
  if (article.blog_planner) body.ending_section = generationEndingSection.value
  if (regenerating) body.force_regenerate = true
  saving.value = true
  try {
    const job = await request<ArticleGenerationJob>(
      `/api/v1/editorial/websites/${article.website_id}/articles/${article.id}/${endpointAction}`,
      { method: 'POST', body },
    )
    if (version !== articleVersion) return
    fixWithAiOpen.value = false
    regenerateConfirmOpen.value = false
    generationJob.value = job
    startGenerationPolling(job.id)
    toast.add({
      title: fixing
        ? 'AI correction queued'
        : regenerating
          ? 'Article regeneration queued'
          : 'Article generation queued',
      description: regenerating
        ? 'Generating a fresh draft in the background. The previous saved version stays in revision history.'
        : 'The draft will remain unapproved.',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: fixing
        ? 'AI correction not started'
        : regenerating
          ? 'Article regeneration not started'
          : 'Article generation not started',
      description: extractErrorMessage(error, 'Could not queue the background job.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function cancelArticleGeneration() {
  if (!generationJob.value) return
  try {
    generationJob.value = await request<ArticleGenerationJob>(
      `/api/v1/ai/jobs/${generationJob.value.id}/cancel`,
      { method: 'POST' },
    )
    stopGenerationPolling()
    toast.add({ title: 'Cancellation requested', color: 'neutral' })
  }
  catch (error) {
    toast.add({
      title: 'Could not cancel generation',
      description: extractErrorMessage(error, 'The job may already be complete.'),
      color: 'error',
    })
  }
}

async function retryArticleGeneration() {
  if (!generationJob.value) return
  try {
    const job = await request<ArticleGenerationJob>(
      `/api/v1/ai/jobs/${generationJob.value.id}/retry`,
      { method: 'POST' },
    )
    generationJob.value = job
    startGenerationPolling(job.id)
    toast.add({ title: 'Article generation retried', color: 'success' })
  }
  catch (error) {
    toast.add({
      title: 'Could not retry generation',
      description: extractErrorMessage(error, 'Could not queue a retry.'),
      color: 'error',
    })
  }
}

async function loadArticlePublicationJob(articleId: number) {
  if (!websiteId.value) return
  const version = articleVersion
  const jobs = await request<ArticlePublicationJob[]>(
    `/api/v1/editorial/websites/${websiteId.value}/articles/${articleId}/publication-jobs`,
  )
  if (version !== articleVersion) return
  const activeJob = jobs.find(job => ['queued', 'processing'].includes(job.status))
  publicationJob.value = activeJob || jobs[0] || null
  if (activeJob) startPublicationPolling(activeJob.id)
  else stopPublicationPolling()
}

function startPublicationPolling(jobId: number) {
  stopPublicationPolling()
  void pollPublicationJob(jobId)
}

function scheduleNextPublicationPoll(job: ArticlePublicationJob) {
  stopPublicationPolling()
  const scheduled = scheduledPublicationAt(job)
  const delayMs = isScheduledPublicationJob(job) && scheduled && Date.parse(scheduled) - Date.now() > 30_000
    ? 30_000
    : 3000
  publicationPoll = setTimeout(() => void pollPublicationJob(job.id), delayMs)
}

async function pollPublicationJob(jobId: number) {
  if (publicationPollBusy) return
  publicationPollBusy = true
  const version = articleVersion
  try {
    const job = await request<ArticlePublicationJob>(
      `/api/v1/editorial/publication-jobs/${jobId}`,
    )
    if (version !== articleVersion) return
    publicationJob.value = job
    if (['completed', 'failed', 'verification_required'].includes(job.status)) {
      stopPublicationPolling()
      if (job.status === 'completed') {
        const article = selectedArticle.value
        if (article && !draftDirty.value) await selectArticle(article.id)
        toast.add({ title: 'Article sent to the CMS', color: 'success' })
      }
      else if (job.status === 'failed') {
        toast.add({
          title: 'Article publication failed',
          description: job.error_message || 'The CMS did not accept the article.',
          color: 'error',
        })
      }
    }
    else {
      scheduleNextPublicationPoll(job)
    }
  }
  catch (error) {
    stopPublicationPolling()
    toast.add({
      title: 'Could not track publication',
      description: extractErrorMessage(error, 'The CMS job may still be running.'),
      color: 'error',
    })
  }
  finally {
    publicationPollBusy = false
  }
}

function selectProfileForEditing(profile: ArticlePublishingProfile) {
  editingProfileId.value = profile.id
  profileMediumId.value = profile.medium_id ?? 0
  profilePlatform.value = profile.platform
  profileName.value = profile.name
  profileDestinationUrl.value = profile.destination_url || ''
  profileApiUrl.value = profile.api_url || ''
  profileAccountId.value = profile.account_id || ''
  wordpressAuthor.value = String(profile.settings_json?.author ?? '')
  wordpressCategories.value = profile.settings_json?.categories?.join(', ') ?? ''
  wordpressTags.value = profile.settings_json?.tags?.join(', ') ?? ''
  bloggerLabels.value = profile.settings_json?.labels?.join(', ') ?? ''
  telegraphShortName.value = profile.settings_json?.short_name ?? ''
  telegraphAuthor.value = profile.settings_json?.author_name ?? ''
  telegraphAuthorUrl.value = profile.settings_json?.author_url ?? ''
  telegraphAccessToken.value = ''
  telegraphAutoPublish.value = Boolean(profile.auto_publish_enabled)
  blogOptions.value = []
  bloggerBlog.value = ''
  wordpressUsername.value = ''
  wordpressApplicationPassword.value = ''
  bloggerClientId.value = ''
  bloggerClientSecret.value = ''
  bloggerRefreshToken.value = ''
}

function clearProfileForm() {
  editingProfileId.value = undefined
  profileMediumId.value = 0
  profilePlatform.value = 'wordpress'
  wordpressAuthor.value = ''
  wordpressCategories.value = ''
  wordpressTags.value = ''
  bloggerLabels.value = ''
  telegraphShortName.value = ''
  telegraphAuthor.value = ''
  telegraphAuthorUrl.value = ''
  telegraphAccessToken.value = ''
  telegraphAutoPublish.value = false
  blogOptions.value = []
  bloggerBlog.value = ''
  profileName.value = ''
  profileDestinationUrl.value = ''
  profileApiUrl.value = ''
  profileAccountId.value = ''
  wordpressUsername.value = ''
  wordpressApplicationPassword.value = ''
  bloggerClientId.value = ''
  bloggerClientSecret.value = ''
  bloggerRefreshToken.value = ''
}

function chooseMedium(id: number) {
  profileMediumId.value = id
  const medium = editorialMediums.value.find(item => item.id === id)
  if (!medium) return
  const existing = publishingProfiles.value.find(profile => profile.medium_id === id)
  if (existing) {
    selectProfileForEditing(existing)
    return
  }
  const platform = cmsOptions.find(option => option.value === medium.platform_key)
  if (platform) {
    profilePlatform.value = platform.value
    profileName.value = medium.account_name
    profileDestinationUrl.value = medium.profile_url ?? ''
  }
}

function cmsPath(profileId?: number) {
  const path = `/api/v1/editorial/websites/${websiteId.value}/publishing-profiles`
  return profileId ? `${path}/${profileId}` : path
}

function replaceCmsProfile(profile: ArticlePublishingProfile) {
  publishingProfiles.value = [
    ...publishingProfiles.value.filter(item => item.id !== profile.id), profile,
  ]
  selectProfileForEditing(profile)
}

function commaSeparated(input: string) {
  return input.split(',').map(item => item.trim()).filter(Boolean)
}

async function savePublishingProfile() {
  if (!websiteId.value || !profileName.value.trim() || saving.value) return
  if (isMediumScope.value && !editingProfileId.value && !profileMediumId.value) {
    toast.add({
      title: 'Choose an editorial medium',
      description: 'Medium publishing profiles must be linked to an editorial medium.',
      color: 'warning',
    })
    return
  }
  if (profilePlatform.value === 'wordpress_com') {
    toast.add({
      title: 'Manage WordPress.com in Mediums',
      description: 'Connect and edit WordPress.com accounts from Mediums so OAuth credentials stay managed securely.',
      color: 'warning',
    })
    return
  }
  saving.value = true
  try {
    const platform = profilePlatform.value
    const rawCredentials = platform === 'wordpress'
      ? { username: wordpressUsername.value, application_password: wordpressApplicationPassword.value }
      : platform === 'blogger'
        ? { client_id: bloggerClientId.value, client_secret: bloggerClientSecret.value, refresh_token: bloggerRefreshToken.value }
        : { access_token: telegraphAccessToken.value }
    const credentials = Object.fromEntries(Object.entries(rawCredentials)
      .flatMap(([key, value]) => value?.trim() ? [[key, value.trim()]] : []))
    const settings = platform === 'wordpress'
      ? {
          author: wordpressAuthor.value.trim() ? Number(wordpressAuthor.value) : undefined,
          categories: commaSeparated(wordpressCategories.value).map(Number),
          tags: commaSeparated(wordpressTags.value).map(Number),
        }
      : platform === 'blogger'
        ? { labels: commaSeparated(bloggerLabels.value) }
        : { short_name: telegraphShortName.value.trim(), author_name: telegraphAuthor.value.trim(), author_url: telegraphAuthorUrl.value.trim() }
    const existing = publishingProfiles.value.find(profile => profile.id === editingProfileId.value)
    const destination = platform === 'telegraph' ? 'https://telegra.ph' : profileDestinationUrl.value.trim()
    const apiUrl = profileApiUrl.value.trim() || null
    const account = profileAccountId.value.trim() || null
    const body = {
      name: profileName.value.trim(),
      ...(!existing
        ? { platform, ...(isMediumScope.value && profileMediumId.value ? { medium_id: profileMediumId.value } : {}) }
        : {}),
      ...(destination && existing?.destination_url !== destination ? { destination_url: destination } : {}),
      ...(apiUrl !== (existing?.api_url ?? null) ? { api_url: apiUrl } : {}),
      ...(account !== (existing?.account_id ?? null) ? { account_id: account } : {}),
      ...(Object.keys(credentials).length ? { credentials } : {}),
      ...(existing && platform === 'telegraph' && existing.connection_status === 'connected' && !Object.keys(credentials).length
        ? { auto_publish_enabled: telegraphAutoPublish.value }
        : {}),
      settings,
    }
    const siteId = websiteId.value
    const profile = await request<ArticlePublishingProfile>(cmsPath(editingProfileId.value), {
      method: editingProfileId.value ? 'PATCH' : 'POST',
      body,
    })
    if (siteId !== websiteId.value) return
    replaceCmsProfile(profile)
    toast.add({ title: 'Publishing profile saved', color: 'success' })
  }
  catch (error) {
    toast.add({
      title: 'Publishing profile could not be saved',
      description: extractErrorMessage(error, 'Could not save this CMS profile.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function loadBloggerBlogs() {
  if (!editingProfileId.value || cmsActionBusy.value) return
  const id = editingProfileId.value
  const siteId = websiteId.value
  cmsActionBusy.value = true
  try {
    const blogs = await request<{ id: string; name: string; url: string }[]>(`${cmsPath(id)}/blogger-blogs`)
    if (siteId !== websiteId.value || id !== editingProfileId.value) return
    blogOptions.value = blogs
    if (!blogOptions.value.length) toast.add({ title: 'No Blogger blogs are available for this connection', color: 'warning' })
  }
  catch (error) {
    toast.add({ title: 'Could not load Blogger blogs', description: extractErrorMessage(error), color: 'error' })
  }
  finally {
    cmsActionBusy.value = false
  }
}

function chooseBloggerBlog(id: string) {
  bloggerBlog.value = id
  const blog = blogOptions.value.find(item => item.id === id)
  if (!blog) return
  profileAccountId.value = blog.id
  profileDestinationUrl.value = blog.url
}

async function createTelegraphAccount() {
  const profile = telegraphTarget.value
  const siteId = websiteId.value
  if (!profile || !siteId || cmsActionBusy.value) return
  cmsActionBusy.value = true
  try {
    const updated = await request<ArticlePublishingProfile>(`${cmsPath(profile.id)}/telegraph-account`, { method: 'POST', body: { confirmed: true } })
    if (siteId === websiteId.value) replaceCmsProfile(updated)
    toast.add({ title: 'Telegraph account created', color: 'success' })
  }
  catch (error) {
    toast.add({ title: 'Telegraph account creation could not be confirmed', description: extractErrorMessage(error), color: 'error' })
  }
  finally {
    cmsActionBusy.value = false
    telegraphConfirm.value = false
    telegraphTarget.value = null
  }
}

async function loadEditorialMediums() {
  try {
    const data = await mediumApi.list({ category: 'editorial', is_active: true })
    allEditorialMediums.value = data.items
  }
  catch (error) {
    toast.add({ title: 'Could not list Editorial Mediums', description: extractErrorMessage(error), color: 'error' })
  }
}

async function testPublishingProfile(profile: ArticlePublishingProfile) {
  if (!websiteId.value) return
  try {
    const updated = await request<ArticlePublishingProfile>(
      `/api/v1/editorial/websites/${websiteId.value}/publishing-profiles/${profile.id}/test`,
      { method: 'POST' },
    )
    publishingProfiles.value = publishingProfiles.value.map(item =>
      item.id === updated.id ? updated : item,
    )
    selectProfileForEditing(updated)
    toast.add({ title: 'CMS connection verified', color: 'success' })
  }
  catch (error) {
    toast.add({
      title: 'CMS connection failed',
      description: extractErrorMessage(error, 'Check the destination and credentials.'),
      color: 'error',
    })
  }
}

async function togglePublishingProfile(profile: ArticlePublishingProfile) {
  if (!websiteId.value) return
  try {
    const updated = await request<ArticlePublishingProfile>(
      `/api/v1/editorial/websites/${websiteId.value}/publishing-profiles/${profile.id}`,
      { method: 'PATCH', body: { enabled: !profile.enabled } },
    )
    publishingProfiles.value = publishingProfiles.value.map(item =>
      item.id === updated.id ? updated : item,
    )
    if (updated.enabled) publishProfileId.value = updated.id
    toast.add({
      title: updated.enabled ? 'CMS profile enabled' : 'CMS profile disabled',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Could not update CMS profile',
      description: extractErrorMessage(error, 'Test the connection before enabling it.'),
      color: 'error',
    })
  }
}

async function toggleTelegraphAutoPublish(profile: ArticlePublishingProfile) {
  if (!websiteId.value || profile.platform !== 'telegraph') return
  try {
    const updated = await request<ArticlePublishingProfile>(
      `/api/v1/editorial/websites/${websiteId.value}/publishing-profiles/${profile.id}`,
      { method: 'PATCH', body: { auto_publish_enabled: !profile.auto_publish_enabled } },
    )
    replaceCmsProfile(updated)
    toast.add({
      title: updated.auto_publish_enabled ? 'Telegraph auto-publish enabled' : 'Telegraph auto-publish paused',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Could not update Telegraph auto-publish',
      description: extractErrorMessage(error, 'Test the Telegraph connection before enabling auto-publish.'),
      color: 'error',
    })
  }
}

async function assignPostingMedium() {
  const siteId = websiteId.value
  const article = selectedArticle.value
  const nextMediumId = selectedPostingMediumId.value
  if (!siteId || !article || !nextMediumId || reassigningMedium.value) return
  reassigningMedium.value = true
  try {
    await request(
      `/api/v1/editorial/websites/${siteId}/topics/${article.topic_id}`,
      {
        method: 'PATCH',
        body: { medium_id: nextMediumId },
      },
    )
    await selectArticle(article.id)
    void loadTopics()
    const readyProfile = availablePublishProfiles.value[0]
    if (readyProfile) {
      publishProfileId.value = readyProfile.id
      toast.add({
        title: 'Posting medium updated',
        description: `Ready to publish to ${readyProfile.name} (${readyProfile.platform}).`,
        color: 'success',
      })
    }
    else {
      profileMediumId.value = nextMediumId
      toast.add({
        title: 'Posting medium updated',
        description: 'Connect or enable a publishing profile for this medium before publishing.',
        color: 'info',
      })
    }
  }
  catch (error) {
    toast.add({
      title: 'Could not switch posting medium',
      description: extractErrorMessage(
        error,
        'Check that the selected Editorial Medium is active and has available posting quota.',
      ),
      color: 'error',
    })
  }
  finally {
    reassigningMedium.value = false
  }
}

async function publishArticle() {
  if (!websiteId.value || !selectedArticle.value || !publishProfileId.value) return
  if (requestedPublishStatus.value === 'schedule' && !scheduledPublishAt.value) {
    toast.add({
      title: 'Choose a scheduled publication time',
      description: 'WordPress.com uses the selected Asia/Manila time for native scheduling.',
      color: 'warning',
    })
    return
  }
  const scheduledAt = requestedPublishStatus.value === 'schedule'
    ? manilaDateTimeToUtc(scheduledPublishAt.value)
    : undefined
  if (requestedPublishStatus.value === 'schedule'
    && (!scheduledAt || Date.parse(scheduledAt) <= Date.now())) {
    toast.add({
      title: 'Choose a future publication time',
      description: 'Enter a valid future date and time in Asia/Manila.',
      color: 'warning',
    })
    return
  }
  saving.value = true
  try {
    const featuredImage = wordpressFeaturedImage.value
    const result = await request<{ job: ArticlePublicationJob; notice?: string }>(
      `/api/v1/editorial/websites/${websiteId.value}/articles/${selectedArticle.value.id}/publish/${publishProfileId.value}`,
      {
        method: 'POST',
        body: {
          requested_status: requestedPublishStatus.value,
          ...(scheduledAt ? { scheduled_at: scheduledAt } : {}),
          ...(publishPlatform.value === 'wordpress_com'
            && featuredImage
            && featuredImage.mediumId === publishProfile.value?.medium_id
            ? { featured_image_id: featuredImage.id }
            : {}),
        },
      },
    )
    publicationJob.value = result.job
    startPublicationPolling(result.job.id)
    try {
      publications.value = await request<typeof publications.value>(
        `/api/v1/editorial/websites/${websiteId.value}/articles/${selectedArticle.value.id}/publications`,
      )
    }
    catch {
      // Keep existing list if history refresh fails transiently
    }
    const scheduledTime = scheduledPublicationAt(result.job)
    const isAutoScheduled = isScheduledPublicationJob(result.job)
    toast.add({
      title: isAutoScheduled ? 'Scheduled for automatic publication' : 'Article publication queued',
      description: isAutoScheduled && scheduledTime
        ? `Automation will publish this article automatically at ${formatDateTime(scheduledTime)}.`
        : result.notice || 'The background worker will publish through the selected CMS API.',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Article not queued',
      description: extractErrorMessage(error, 'Approve the article and check the CMS profile.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function uploadWordPressFeaturedImage(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  const mediumId = publishProfile.value?.medium_id
  if (!file || !mediumId || uploadingWordPressImage.value) return
  uploadingWordPressImage.value = true
  try {
    const uploaded = await wordpressComApi.uploadMedia(mediumId, file)
    if (!Number.isSafeInteger(uploaded.id) || uploaded.id <= 0) {
      throw new Error('WordPress.com did not return a valid media ID.')
    }
    wordpressFeaturedImage.value = { id: uploaded.id, mediumId, url: uploaded.url }
    toast.add({ title: 'Featured image uploaded to WordPress.com', color: 'success' })
  }
  catch (error) {
    toast.add({
      title: 'Featured image upload failed',
      description: extractErrorMessage(error, 'Could not upload the image to WordPress.com.'),
      color: 'error',
    })
  }
  finally {
    uploadingWordPressImage.value = false
    input.value = ''
  }
}

async function generatePostingImage() {
  const article = selectedArticle.value
  if (!websiteId.value || !article || !canUseEditorialAiImages.value || generatingPostingImage.value) return
  generatingPostingImage.value = true
  try {
    const wasDirty = draftDirty.value
    const result = await request<EditorialArticleImageResponse>(
      `/api/v1/editorial/websites/${websiteId.value}/articles/${article.id}/generate-image`,
      {
        method: 'POST',
        body: {
          target: 'featured',
          ...(postingImagePrompt.value.trim() ? { prompt: postingImagePrompt.value.trim() } : {}),
        },
      },
    )
    const featuredMediaId = result.featured_media_id ?? result.media.id
    const previewUrl = `/api/v1/media/${result.media.id}/file`
    if (selectedArticle.value?.id === article.id) {
      selectedArticle.value.featured_media_id = featuredMediaId
      selectedArticle.value.featured_image_url = previewUrl
      wordpressFeaturedImage.value = null
      if (!wasDirty) {
        savedSnapshot.value = JSON.stringify(selectedArticle.value)
      }
      else if (savedSnapshot.value) {
        try {
          const parsed = JSON.parse(savedSnapshot.value) as Article
          parsed.featured_media_id = featuredMediaId
          parsed.featured_image_url = previewUrl
          savedSnapshot.value = JSON.stringify(parsed)
        }
        catch {
          // Leave existing dirty baseline intact when JSON parsing fails.
        }
      }
    }
    toast.add({
      title: 'Featured image generated',
      description: 'Generated with the AI Image Generator and attached for posting.',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Image generation failed',
      description: extractErrorMessage(error, 'Could not generate an image. Verify Gemini Imagen configuration.'),
      color: 'error',
    })
  }
  finally {
    generatingPostingImage.value = false
  }
}

async function clearPostingFeaturedImage() {
  const article = selectedArticle.value
  if (!article || editorLocked.value) return
  wordpressFeaturedImage.value = null
  if (article.featured_media_id == null && !article.featured_image_url) return
  article.featured_media_id = null
  article.featured_image_url = null
  await saveArticle(true)
}

async function reconcileWordPressPublication(record: ArticlePublicationRecordItem) {
  if (reconcilingRecordId.value !== null || !selectedArticle.value) return
  reconcilingRecordId.value = record.id
  try {
    const updated = await wordpressComApi.reconcilePublication<ArticlePublicationRecordItem>(record.id)
    publications.value = publications.value.map(item => item.id === updated.id ? updated : item)
    toast.add({
      title: 'WordPress.com publication reconciled',
      description: `Status is now ${humanizeCategory(updated.status)}.`,
      color: updated.status === 'published' || updated.status === 'scheduled' ? 'success' : 'info',
    })
    await selectArticle(selectedArticle.value.id)
  }
  catch (error) {
    toast.add({
      title: 'Reconciliation failed',
      description: extractErrorMessage(error, 'Could not verify the remote WordPress.com post.'),
      color: 'error',
    })
  }
  finally {
    reconcilingRecordId.value = null
  }
}

function publicationStatusColor(status: string) {
  if (status === 'published') return 'success'
  if (status === 'scheduled' || status === 'approved') return 'primary'
  if (status === 'queued' || status === 'submitting') return 'info'
  if (status === 'reconciliation_required') return 'warning'
  if (status === 'failed' || status === 'cancelled') return 'error'
  return 'neutral'
}

async function retryArticlePublication() {
  if (!publicationJob.value) return
  try {
    const job = await request<ArticlePublicationJob>(
      `/api/v1/editorial/publication-jobs/${publicationJob.value.id}/retry`,
      { method: 'POST' },
    )
    publicationJob.value = job
    startPublicationPolling(job.id)
  }
  catch (error) {
    toast.add({
      title: 'Could not retry publication',
      description: extractErrorMessage(error, 'The publication cannot be retried.'),
      color: 'error',
    })
  }
}

async function saveArticle(showToast = true): Promise<boolean> {
  const article = selectedArticle.value
  if (!article || !draftDirty.value) return true
  if (draftSaving.value || editorLocked.value) return false
  clearAutosave()
  draftSaving.value = true
  saveError.value = ''
  const snapshot = draftSnapshot.value
  const root = `/api/v1/editorial/websites/${article.website_id}/articles/${article.id}`
  try {
    const saved = await request<Article>(root, {
      method: 'PUT',
      body: {
        title: article.title,
        slug: article.slug,
        focus_keyphrase: article.focus_keyphrase,
        secondary_keywords: article.secondary_keywords_json,
        seo_title: article.seo_title,
        meta_description: article.meta_description,
        body_html: article.body_html,
        body_markdown: article.body_markdown,
        status: ['pending_review', 'needs_review', 'awaiting_source_update', 'archived'].includes(article.status)
          ? article.status
          : 'draft',
        featured_media_id: article.featured_media_id,
        change_note: showToast ? 'Saved from article editor' : 'Autosaved from article editor',
      },
    })
    if (selectedArticle.value !== article) return true
    if (draftSnapshot.value === snapshot) setArticle(saved)
    else {
      savedSnapshot.value = JSON.stringify(saved)
      article.status = saved.status
    }
    syncTopicArticle(saved)
    try {
      const loaded = await request<typeof revisions.value>(`${root}/revisions`)
      if (selectedArticle.value?.id === saved.id) revisions.value = loaded
    }
    catch {
      toast.add({ title: 'Draft saved. Refresh to load its revision history.', color: 'neutral' })
    }
    if (showToast) toast.add({ title: 'Draft saved', color: 'success' })
    return true
  }
  catch (error) {
    saveError.value = extractErrorMessage(error, 'Could not save this article.')
    return false
  }
  finally {
    draftSaving.value = false
    if (!saveError.value) scheduleAutosave()
  }
}

async function approveArticle() {
  const schedule = websiteBlog.value ? manilaDateTimeToUtc(websiteBlogTime.value) : null
  if (websiteBlog.value && !schedule) {
    toast.add({ title: 'Choose a publication time', color: 'error' })
    return
  }
  if (!await saveArticle(false) || !selectedArticle.value) return
  const article = selectedArticle.value
  saving.value = true
  try {
    const approved = await request<Article>(
      article.website_blog
        ? `/api/v1/blog-generation/${article.website_id}/articles/${article.id}/approve`
        : `/api/v1/editorial/websites/${article.website_id}/articles/${article.id}/approve`,
      { method: 'POST', ...(schedule ? { body: { scheduled_at: schedule } } : {}) },
    )
    websiteBlogApprovalOpen.value = false
    setArticle(approved)
    syncTopicArticle(approved)
    await selectArticle(approved.id)
    toast.add({
      title: approved.status === 'scheduled' ? 'Article queued for publishing'
        : approved.website_blog ? 'Ready for manual posting' : 'Article approved',
      description: approved.status === 'scheduled' && approved.topic_target_publish_at
        ? formatDateTime(approved.topic_target_publish_at)
        : approved.topic_target_publish_at && !approved.website_blog
          ? 'No automatic publication was scheduled. Check the assigned publishing profile or post manually.'
          : undefined,
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Could not approve article',
      description: extractErrorMessage(error, 'Save an article body before approving.'),
      color: 'error',
    })
    if ((error as { statusCode?: number } | null)?.statusCode === 422
      && selectedArticle.value?.id === article.id && !draftDirty.value) {
      await selectArticle(article.id).catch(() => undefined)
    }
  }
  finally {
    saving.value = false
  }
}

async function updateWebsiteBlog(action: 'reschedule' | 'reject' | 'cancel') {
  const article = selectedArticle.value
  if (!article?.website_blog || saving.value) return
  const schedule = action === 'reschedule' ? manilaDateTimeToUtc(websiteBlogTime.value) : null
  if (action === 'reschedule' && (!schedule || Date.parse(schedule) <= Date.now())) {
    toast.add({ title: 'Choose a future publication time', color: 'error' })
    return
  }
  if (action === 'reschedule' && !await saveArticle(false)) return
  saving.value = true
  try {
    await request(`/api/v1/blog-generation/${article.website_id}/articles/${article.id}/${action}`, {
      method: 'POST',
      ...(schedule ? { body: { scheduled_at: schedule } } : {}),
    })
    websiteBlogRemoval.value = null
    websiteBlogRescheduleOpen.value = false
    if (action === 'reject') {
      clearArticle()
      if (route.query.id || route.query.article_id) {
        const nextQuery = { ...route.query }
        delete nextQuery.id
        delete nextQuery.article_id
        await router.replace({ query: nextQuery })
      }
      await loadTopics()
      toast.add({
        title: 'Article rejected and removed',
        description: 'The article was permanently deleted and its keyword and posting slot are available again.',
        color: 'success',
      })
    }
    else {
      await selectArticle(article.id)
      toast.add({
        title: action === 'reschedule' ? 'Publication time updated' : 'Keyword and posting slot released',
        color: 'success',
      })
    }
  }
  catch (error) {
    toast.add({ title: 'Could not update the article', description: extractErrorMessage(error), color: 'error' })
  }
  finally {
    saving.value = false
  }
}

async function rejectEditorialArticle() {
  const article = selectedArticle.value
  if (!article || saving.value) return
  saving.value = true
  try {
    await request(`/api/v1/editorial/websites/${article.website_id}/articles/${article.id}/reject`, {
      method: 'POST',
    })
    editorialRejectOpen.value = false
    clearArticle()
    if (route.query.id || route.query.article_id) {
      const nextQuery = { ...route.query }
      delete nextQuery.id
      delete nextQuery.article_id
      await router.replace({ query: nextQuery })
    }
    await loadTopics()
    toast.add({
      title: 'Article rejected and removed',
      description: 'The article was permanently deleted and its keyword and posting slot are available again.',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Could not reject article',
      description: extractErrorMessage(error),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function validateArticle() {
  const article = selectedArticle.value
  if (!article || !await saveArticle(false) || article.id !== selectedArticle.value?.id) return
  const version = articleVersion
  const snapshot = draftSnapshot.value
  try {
    const result = await request<ValidationResult>(
      `/api/v1/editorial/websites/${article.website_id}/articles/${article.id}/validation`,
    )
    if (version === articleVersion) {
      validation.value = result
      validatedSnapshot.value = snapshot
    }
  }
  catch (error) {
    toast.add({
      title: 'Validation failed',
      description: extractErrorMessage(error, 'Could not validate this article.'),
      color: 'error',
    })
  }
}

async function recordManualPublication() {
  if (!websiteId.value || !selectedArticle.value || !publishedUrl.value.trim()) return
  saving.value = true
  try {
    await request(
      `/api/v1/editorial/websites/${websiteId.value}/articles/${selectedArticle.value.id}/manual-publication`,
      { method: 'POST', body: { published_url: publishedUrl.value.trim() } },
    )
    publishedUrl.value = ''
    await loadEditor()
    toast.add({
      title: 'Publication URL recorded',
      description: 'This is marked as administrator-reported and is not API-verified.',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Publication not recorded',
      description: extractErrorMessage(error, 'Could not record this URL.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function addSource() {
  if (!websiteId.value || !selectedArticle.value || (!sourceUrl.value.trim() && !sourceNotes.value.trim())) return
  saving.value = true
  try {
    await request(
      `/api/v1/editorial/websites/${websiteId.value}/articles/${selectedArticle.value.id}/sources`,
      {
        method: 'POST',
        body: {
          source_url: sourceUrl.value.trim() || undefined,
          reference_notes: sourceNotes.value.trim() || undefined,
        },
      },
    )
    sourceUrl.value = ''
    sourceNotes.value = ''
    sources.value = await request<ArticleSource[]>(
      `/api/v1/editorial/websites/${websiteId.value}/articles/${selectedArticle.value.id}/sources`,
    )
  }
  catch (error) {
    toast.add({
      title: 'Source not added',
      description: extractErrorMessage(error, 'Could not save this research reference.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function recommendLinks() {
  if (!websiteId.value || !selectedArticle.value) return
  saving.value = true
  try {
    links.value = await request<ArticleLink[]>(
      `/api/v1/editorial/websites/${websiteId.value}/articles/${selectedArticle.value.id}/links/recommend`,
      { method: 'POST' },
    )
  }
  catch (error) {
    toast.add({
      title: 'Link recommendations unavailable',
      description: extractErrorMessage(error, 'Could not recommend internal links.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function refreshAfterReplacementLinks() {
  const article = selectedArticle.value
  if (!article) return
  try {
    await selectArticle(article.id)
  }
  catch (error) {
    toast.add({
      title: 'Replacement links saved',
      description: extractErrorMessage(error, 'Refresh to see the current article status.'),
      color: 'warning',
    })
  }
}

function downloadArticleFile(article: Article, value: string, format: 'html' | 'markdown' | 'json') {
  const mime = { html: 'text/html', markdown: 'text/markdown', json: 'application/json' }[format]
  const blobUrl = URL.createObjectURL(new Blob([value], { type: `${mime};charset=utf-8` }))
  const anchor = document.createElement('a')
  anchor.href = blobUrl
  anchor.download = `${article.slug || 'article'}.${format === 'markdown' ? 'md' : format}`
  anchor.click()
  URL.revokeObjectURL(blobUrl)
}

async function downloadExport(format: 'html' | 'markdown' | 'json') {
  if (!await saveArticle(false) || !selectedArticle.value) return
  const article = selectedArticle.value
  const value = format === 'html'
    ? article.body_html
    : format === 'markdown'
      ? article.body_markdown
      : JSON.stringify(article, null, 2)
  downloadArticleFile(article, value, format)
}

async function downloadApprovedBlog() {
  const article = selectedArticle.value
  if (!article?.website_blog || draftDirty.value || editorLocked.value) return
  try {
    const markdown = await request<string>(
      `/api/v1/blog-generation/${article.website_id}/articles/${article.id}/export`,
    )
    downloadArticleFile(article, markdown, 'markdown')
  }
  catch (error) {
    toast.add({ title: 'Could not export the approved article', description: extractErrorMessage(error), color: 'error' })
  }
}

function insertLink(link?: Pick<ArticleLink, 'target_url' | 'anchor_text'>) {
  if (editorLocked.value) return
  if (editorMode.value === 'html') setEditorMode('visual')
  if (!editor.value) return
  if (link) {
    const href = link.target_url.trim()
    if (!isSafeHttpUrl(href)) return
    const text = link.anchor_text.trim() || href
    editor.value.chain().focus().insertContent({
      type: 'text',
      text,
      marks: [{ type: 'link', attrs: { href } }],
    }).run()
    return
  }
  openLinkModal()
}

function openLinkModal() {
  if (editorLocked.value) return
  if (editorMode.value === 'html') setEditorMode('visual')
  linkSearchQuery.value = ''
  const currentHref = String(editor.value?.getAttributes('link').href || '')
  linkUrlInput.value = currentHref || 'https://'
  if (editor.value && !editor.value.state.selection.empty) {
    const { from, to } = editor.value.state.selection
    linkTextInput.value = editor.value.state.doc.textBetween(from, to, ' ').trim()
  }
  else {
    linkTextInput.value = ''
  }
  linkModalOpen.value = true
  if (websiteId.value && !approvedInternalTargets.value.length && !loadingInternalTargets.value) {
    void loadApprovedInternalTargets(websiteId.value)
  }
}

function pickApprovedInternalTarget(entry: ApprovedKeywordMapEntry, insertImmediately: boolean) {
  const anchor = entry.anchor_text_variations?.[0]?.trim() || entry.focus_keyphrase || entry.title || entry.canonical_url
  if (insertImmediately) {
    insertLink({ target_url: entry.canonical_url, anchor_text: linkTextInput.value.trim() || anchor })
    linkModalOpen.value = false
    return
  }
  linkUrlInput.value = entry.canonical_url
  if (!linkTextInput.value.trim()) linkTextInput.value = anchor
}

function applyLinkModal() {
  if (!editor.value) return
  const url = linkUrlInput.value.trim()
  if (!isSafeHttpUrl(url)) {
    toast.add({
      title: 'Enter a valid URL',
      description: 'Links must start with http:// or https://.',
      color: 'warning',
    })
    return
  }
  const text = linkTextInput.value.trim()
  if (editor.value.state.selection.empty) {
    editor.value.chain().focus().insertContent({
      type: 'text',
      text: text || url,
      marks: [{ type: 'link', attrs: { href: url } }],
    }).run()
  }
  else if (text) {
    editor.value.chain().focus().insertContent({
      type: 'text',
      text,
      marks: [{ type: 'link', attrs: { href: url } }],
    }).run()
  }
  else {
    editor.value.chain().focus().extendMarkRange('link').setLink({ href: url }).run()
  }
  linkModalOpen.value = false
}

function removeActiveLink() {
  editor.value?.chain().focus().extendMarkRange('link').unsetLink().run()
  linkModalOpen.value = false
}

function openImageModal(editExisting = false) {
  if (editorLocked.value) return
  if (editorMode.value === 'html') setEditorMode('visual')
  if (editExisting && editor.value?.isActive('image')) {
    const imgAttrs = editor.value.getAttributes('image') as { src?: string; alt?: string }
    const linkAttrs = editor.value.getAttributes('link') as { href?: string }
    editingSelectedImage.value = true
    imageUrlInput.value = imgAttrs.src || 'https://'
    imageAltInput.value = imgAttrs.alt || ''
    imageLinkInput.value = linkAttrs.href || ''
    inlineImagePrompt.value = ''
    imageModalOpen.value = true
    return
  }
  editingSelectedImage.value = false
  imageUrlInput.value = 'https://'
  imageAltInput.value = ''
  imageLinkInput.value = ''
  inlineImagePrompt.value = ''
  imageModalOpen.value = true
}

function insertImageIntoBody(src: string, alt: string, linkUrl = '') {
  if (editorMode.value === 'html' && selectedArticle.value) {
    const escapedSrc = src.replaceAll('"', '&quot;')
    const escapedAlt = alt.replaceAll('"', '&quot;')
    const imgTag = `<img src="${escapedSrc}" alt="${escapedAlt}">`
    const wrapped = linkUrl
      ? `<a href="${linkUrl.replaceAll('"', '&quot;')}" target="_blank" rel="noopener noreferrer">${imgTag}</a>`
      : imgTag
    selectedArticle.value.body_html = `${selectedArticle.value.body_html}\n<figure>${wrapped}</figure>`.trim()
    selectedArticle.value.body_markdown = ''
    return
  }
  if (!editor.value) return
  if (linkUrl) {
    editor.value
      .chain()
      .focus()
      .insertContent({
        type: 'image',
        attrs: { src, alt },
        marks: [{ type: 'link', attrs: { href: linkUrl, target: '_blank', rel: 'noopener noreferrer' } }],
      })
      .run()
    return
  }
  editor.value.chain().focus().setImage({ src, alt }).run()
}

function applyImageModal() {
  const url = imageUrlInput.value.trim()
  if (!isSafeArticleImageUrl(url)) {
    toast.add({
      title: 'Enter a valid image URL',
      description: 'Image URLs must start with http:// or https://.',
      color: 'warning',
    })
    return
  }
  const linkUrl = imageLinkInput.value.trim()
  if (linkUrl && !isSafeArticleImageUrl(linkUrl)) {
    toast.add({
      title: 'Enter a valid link URL',
      description: 'Image link URLs must start with http:// or https://.',
      color: 'warning',
    })
    return
  }
  const alt = imageAltInput.value.trim()
  if (editingSelectedImage.value && editor.value?.isActive('image')) {
    const chain = editor.value.chain().focus().updateAttributes('image', { src: url, alt })
    if (linkUrl) {
      chain.extendMarkRange('link').setLink({ href: linkUrl, target: '_blank', rel: 'noopener noreferrer' }).run()
    }
    else if (editor.value.isActive('link')) {
      chain.extendMarkRange('link').unsetLink().run()
    }
    else {
      chain.run()
    }
    editingSelectedImage.value = false
    imageModalOpen.value = false
    return
  }
  insertImageIntoBody(url, alt, linkUrl)
  imageModalOpen.value = false
}

async function generateAndInsertInlineImage() {
  const article = selectedArticle.value
  if (!websiteId.value || !article || !canUseEditorialAiImages.value || editorLocked.value || generatingInlineImage.value) return
  generatingInlineImage.value = true
  try {
    const result = await request<EditorialArticleImageResponse>(
      `/api/v1/editorial/websites/${websiteId.value}/articles/${article.id}/generate-image`,
      {
        method: 'POST',
        body: {
          target: 'inline',
          ...(inlineImagePrompt.value.trim() ? { prompt: inlineImagePrompt.value.trim() } : {}),
          ...(imageAltInput.value.trim() ? { alt_text: imageAltInput.value.trim() } : {}),
        },
      },
    )
    const alt = imageAltInput.value.trim() || result.media.alt_text || article.title
    insertImageIntoBody(result.public_url, alt)
    imageModalOpen.value = false
    toast.add({
      title: 'Image generated and inserted',
      description: 'Added the AI-generated image into the article body.',
      color: 'success',
    })
  }
  catch (error) {
    toast.add({
      title: 'Image generation failed',
      description: extractErrorMessage(error, 'Could not generate an image. Verify Gemini Imagen configuration.'),
      color: 'error',
    })
  }
  finally {
    generatingInlineImage.value = false
  }
}

function insertQuickHeading(level: 2 | 3 = 2) {
  if (editorLocked.value) return
  if (editorMode.value === 'html') setEditorMode('visual')
  editor.value?.chain().focus().toggleHeading({ level }).run()
}

async function refreshArticles() {
  if (!confirmArticleChange()) return
  void loadTopics()
  if (isMediumScope.value) void loadEditorialMediums()
  if (draftDirty.value && selectedArticle.value) {
    clearAutosave()
    try {
      await selectArticle(selectedArticle.value.id)
    }
    catch (error) {
      toast.add({
        title: 'Could not refresh article',
        description: extractErrorMessage(error, 'The article could not be loaded.'),
        color: 'error',
      })
    }
  }
  else await loadEditor()
}

watch(websiteId, (siteId) => {
  if (selectedArticle.value?.website_id !== siteId) clearArticle()
  publishingProfiles.value = []
  approvedInternalTargets.value = []
  articleKeywordCheckSeq++
  quickKeywordCheckSeq++
  quickKeywordChecking.value = false
  articleKeywordUsage.value = null
  articleKeywordCheckError.value = ''
  quickKeywordUsage.value = null
  quickKeywordError.value = ''
  requestedPublishStatus.value = 'draft'
  scheduledPublishAt.value = ''
  publishedUrl.value = ''
  clearProfileForm()
  void loadEditor()
  if (siteId) void loadApprovedInternalTargets(siteId)
})
watch(
  () => [websiteId.value, selectedArticle.value?.id, selectedArticle.value?.focus_keyphrase],
  ([, artId], [, prevArtId]) => {
    if (!isWebsiteScope.value) return
    void runArticleKeywordCheck(artId !== prevArtId)
  },
)
watch(publishPlatform, (platform, previous) => {
  if (platform === 'telegraph') requestedPublishStatus.value = 'publish'
  else if (previous === 'telegraph') requestedPublishStatus.value = 'draft'
  if (platform !== 'wordpress_com' && requestedPublishStatus.value === 'schedule') {
    requestedPublishStatus.value = 'draft'
  }
})
onBeforeUnmount(() => {
  clearAutosave()
  if (articleKeywordCheckTimer) clearTimeout(articleKeywordCheckTimer)
  stopGenerationPolling()
  stopPublicationPolling()
  window.removeEventListener('beforeunload', warnBeforeUnload)
})
onMounted(async () => {
  syncEditorContent()
  window.addEventListener('beforeunload', warnBeforeUnload)
  if (!uiStore.filtersLoaded) void uiStore.refreshGlobalSelectors()
  void loadTopics()
  if (websiteId.value) void loadApprovedInternalTargets(websiteId.value)
  await Promise.all([loadEditor(), isMediumScope.value && loadEditorialMediums()])
  const routeMedium = Number(route.query.medium_id)
  if (routeMedium && editorialMediums.value.some(item => item.id === routeMedium) && !editingProfileId.value) {
    chooseMedium(routeMedium)
    mediumSettingsOpen.value = true
  }
})

</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <div class="flex flex-wrap items-center gap-2">
          <h1 class="text-2xl font-semibold text-slate-900 dark:text-slate-100">
            {{ isWebsiteScope ? 'Website Blogs' : 'Medium Blogs' }}
          </h1>
          <UBadge :color="isWebsiteScope ? 'primary' : 'info'" variant="subtle" size="sm">
            {{ isWebsiteScope ? 'Website Own Blog' : 'External Editorial Mediums' }}
          </UBadge>
        </div>
        <p class="mt-1 text-sm text-slate-600 dark:text-slate-400">
          {{ isWebsiteScope
            ? 'Review topics and write blog articles across all websites.'
            : 'Review topics for external editorial mediums across all websites.' }}
        </p>
      </div>
      <div class="flex flex-wrap gap-2">
        <UButton
          v-if="isWebsiteScope && websiteBlog"
          color="neutral" variant="ghost"
          :to="{ path: '/blog-generation', query: { website_id: websiteId, week: route.query.blog_week || utcToManilaDateTimeInput(websiteBlog.planned_at).slice(0, 10) } }"
        >
          <ArrowLeft class="size-4" /> Blog Generation
        </UButton>
        <UButton
          v-else-if="isWebsiteScope"
          color="neutral" variant="outline"
          :to="{ path: '/blog-generation', query: websiteId ? { website_id: websiteId } : undefined }"
        >
          Blog Generation
        </UButton>
        <template v-else>
          <UButton color="neutral" variant="outline" to="/editorial-planner">
            Editorial Planner
          </UButton>
          <UButton color="neutral" variant="outline" to="/mediums">
            Mediums
          </UButton>
        </template>
        <UButton
          color="neutral"
          variant="ghost"
          :to="{ path: isWebsiteScope ? '/medium-blogs' : '/website-blogs', query: websiteId ? { website_id: websiteId } : undefined }"
        >
          Switch to {{ isWebsiteScope ? 'Medium Blogs' : 'Website Blogs' }}
        </UButton>
        <UButton color="neutral" variant="outline" :disabled="loading || topicsLoading || draftSaving" @click="refreshArticles">
          <RefreshCw class="mr-1 h-4 w-4" /> Refresh
        </UButton>
      </div>
    </div>
    <UAlert
      v-if="errorMessage"
      color="error"
      title="Could not load the article editor"
      :description="errorMessage"
    />
    <details v-if="websiteId" :open="mediumSettingsOpen" class="rounded-lg border border-default bg-default p-4" @toggle="mediumSettingsOpen = ($event.target as HTMLDetailsElement).open">
      <summary class="cursor-pointer text-sm font-semibold">
        {{ isWebsiteScope ? 'Website CMS Profiles' : 'Medium Publishing Profiles' }} · {{ selectedWebsiteName }}
      </summary>
      <div class="mt-4 space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 class="text-sm font-medium">
                {{ isWebsiteScope ? 'Website blog CMS profiles' : 'Editorial medium publishing profiles' }}
              </h3>
              <p class="mt-1 text-xs text-slate-500">
                {{ isWebsiteScope
                  ? 'Connect your website WordPress or Blogger CMS to publish website blog posts.'
                  : 'Configure Telegraph or inspect connected WordPress.com editorial medium profiles.' }}
              </p>
            </div>
            <div class="flex flex-wrap gap-2">
              <UButton v-if="isMediumScope" size="xs" color="neutral" variant="outline" to="/mediums">
                Manage Mediums
              </UButton>
              <UButton size="xs" color="neutral" variant="outline" @click="clearProfileForm">
                New profile
              </UButton>
            </div>
          </div>
          <ul v-if="publishingProfiles.length" class="space-y-2">
            <li
              v-for="profile in publishingProfiles"
              :key="profile.id"
              class="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 p-2 text-xs dark:border-slate-800"
            >
              <button class="text-left" @click="selectProfileForEditing(profile)">
                <strong>{{ profile.name }}</strong>
                <span class="ml-2 text-slate-500">{{ profile.platform }} · {{ profile.connection_status }}</span>
                <span v-if="profile.enabled" class="ml-2 text-green-700 dark:text-green-400">enabled</span>
                <span v-if="profile.auto_publish_enabled" class="ml-2 text-primary-700 dark:text-primary-400">auto-publish</span>
              </button>
              <div class="flex gap-2">
                <UButton
                  v-if="profile.platform === 'telegraph' && (!profile.has_credentials || profile.connection_status === 'error')"
                  size="xs"
                  color="neutral"
                  variant="outline"
                  @click="telegraphTarget = profile; telegraphConfirm = true"
                >
                  {{ profile.has_credentials ? 'Create new Telegraph account' : 'Create Telegraph account' }}
                </UButton>
                <UButton size="xs" color="neutral" variant="outline" @click="testPublishingProfile(profile)">
                  Test connection
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="outline"
                  :disabled="!profile.enabled && profile.connection_status !== 'connected'"
                  @click="togglePublishingProfile(profile)"
                >
                  {{ profile.enabled ? 'Disable' : 'Enable' }}
                </UButton>
                <UButton
                  v-if="profile.platform === 'telegraph'"
                  size="xs"
                  :color="profile.auto_publish_enabled ? 'primary' : 'neutral'"
                  variant="outline"
                  :disabled="profile.connection_status !== 'connected'"
                  @click="toggleTelegraphAutoPublish(profile)"
                >
                  {{ profile.auto_publish_enabled ? 'Auto-publish ON' : 'Auto-publish OFF' }}
                </UButton>
              </div>
            </li>
          </ul>
          <UAlert
            v-if="profilePlatform === 'wordpress_com'"
            color="info"
            title="WordPress.com is managed through Mediums"
            description="Connect, edit defaults, test, reconnect, or disconnect this account in Mediums. OAuth credentials are not entered here."
          >
            <template #actions>
              <UButton
                size="xs"
                color="neutral"
                variant="outline"
                :to="{ path: '/mediums', query: { medium_id: profileMediumId } }"
              >
                Open Medium
              </UButton>
            </template>
          </UAlert>
          <form v-else class="grid gap-3 md:grid-cols-2" @submit.prevent="savePublishingProfile">
            <label v-if="isMediumScope" class="space-y-1 text-sm">
              <span>Editorial Medium</span>
              <USelect
                :model-value="profileMediumId"
                class="block"
                :disabled="!!editingProfileId"
                :items="[
                  { label: 'Choose an editorial medium', value: 0 },
                  ...editorialMediums.map(item => ({ label: `${item.account_name} · ${item.platform_name}`, value: item.id })),
                ]"
                @update:model-value="chooseMedium"
              />
            </label>
            <template v-if="!isMediumScope || editingProfileId || profileMediumId">
            <label class="space-y-1 text-sm">
              <span>Platform</span>
              <USelect
                v-model="profilePlatform"
                :items="cmsPlatformChoices"
                :disabled="!!editingProfileId"
              />
            </label>
            <label class="space-y-1 text-sm">
              <span>Profile name</span>
              <UInput v-model="profileName" required maxlength="150" placeholder="Main blog" />
            </label>
            <label v-if="profilePlatform !== 'telegraph'" class="space-y-1 text-sm">
              <span>{{ profilePlatform === 'wordpress' ? 'WordPress website URL' : 'Blogger URL' }}</span>
              <UInput v-model="profileDestinationUrl" type="url" required placeholder="https://example.com" />
            </label>
            <label v-if="profilePlatform === 'wordpress'" class="space-y-1 text-sm">
              <span>WordPress REST API URL (optional)</span>
              <UInput v-model="profileApiUrl" type="url" placeholder="https://example.com/wp-json" />
            </label>
            <label v-if="profilePlatform === 'blogger'" class="space-y-1 text-sm">
              <span>Blogger blog ID</span>
              <UInput v-model="profileAccountId" inputmode="numeric" placeholder="Numeric blog ID" />
            </label>
            <div v-if="profilePlatform === 'blogger' && editingProfileId" class="space-y-2 md:col-span-2">
              <UButton size="xs" color="neutral" variant="outline" :loading="cmsActionBusy" @click="loadBloggerBlogs">List blogs from saved connection</UButton>
              <USelect v-if="blogOptions.length" :model-value="bloggerBlog" class="ml-2" :items="blogOptions.map(blog => ({ label: blog.name, value: blog.id }))" placeholder="Choose a blog" @update:model-value="chooseBloggerBlog" />
            </div>
            <template v-if="profilePlatform === 'wordpress'">
              <label class="space-y-1 text-sm">
                <span>WordPress username</span>
                <UInput v-model="wordpressUsername" autocomplete="username" />
              </label>
              <label class="space-y-1 text-sm">
                <span>Application Password</span>
                <UInput v-model="wordpressApplicationPassword" type="password" autocomplete="new-password" />
              </label>
              <label class="space-y-1 text-sm">
                <span>Default WordPress author ID</span>
                <UInput v-model="wordpressAuthor" type="number" min="1" step="1" />
              </label>
              <label class="space-y-1 text-sm">
                <span>Category IDs (comma-separated)</span>
                <UInput v-model="wordpressCategories" placeholder="1, 14" />
              </label>
              <label class="space-y-1 text-sm">
                <span>Tag IDs (comma-separated)</span>
                <UInput v-model="wordpressTags" placeholder="4, 17" />
              </label>
            </template>
            <template v-else-if="profilePlatform === 'blogger'">
              <label class="space-y-1 text-sm">
                <span>Google OAuth client ID</span>
                <UInput v-model="bloggerClientId" autocomplete="off" />
              </label>
              <label class="space-y-1 text-sm">
                <span>Google OAuth client secret</span>
                <UInput v-model="bloggerClientSecret" type="password" autocomplete="new-password" />
              </label>
              <label class="space-y-1 text-sm md:col-span-2">
                <span>User-authorized Blogger refresh token</span>
                <UInput v-model="bloggerRefreshToken" type="password" autocomplete="new-password" />
              </label>
              <label class="space-y-1 text-sm">
                <span>Blogger labels (comma-separated)</span>
                <UInput v-model="bloggerLabels" placeholder="News, Updates" />
              </label>
            </template>
            <template v-else>
              <label class="space-y-1 text-sm"><span>Account short name</span><UInput v-model="telegraphShortName" maxlength="32" /></label>
              <label class="space-y-1 text-sm"><span>Author name</span><UInput v-model="telegraphAuthor" maxlength="128" /></label>
              <label class="space-y-1 text-sm"><span>Author URL</span><UInput v-model="telegraphAuthorUrl" type="url" maxlength="512" /></label>
              <label class="space-y-1 text-sm">
                <span>Existing access token</span>
                <UInput
                  v-model="telegraphAccessToken"
                  type="password"
                  autocomplete="new-password"
                  placeholder="60-char hex access_token (not edit.telegra.ph/auth/...)"
                />
              </label>
              <label v-if="editingProfileId" class="flex items-center gap-2 text-sm md:col-span-2">
                <USwitch v-model="telegraphAutoPublish" :disabled="Boolean(telegraphAccessToken.trim())" />
                <span>Automatically approve and schedule Telegraph drafts from approved topics</span>
              </label>
            </template>
            </template>
            <div class="flex flex-wrap items-center gap-2 md:col-span-2">
              <UButton
                type="submit"
                color="neutral"
                variant="outline"
                :disabled="saving || !cmsPlatformChoices.length || (isMediumScope && !editingProfileId && !profileMediumId)"
              >
                {{ editingProfileId ? 'Save profile' : 'Add profile' }}
              </UButton>
              <span v-if="isMediumScope && !editingProfileId && !profileMediumId" class="text-xs text-muted">Choose an editorial medium to configure its publishing profile.</span>
              <span v-else-if="!cmsPlatformChoices.length" class="text-xs text-muted">Use the article export for this destination.</span>
              <span v-else-if="profilePlatform === 'blogger'" class="text-xs text-muted">Use a refresh token authorized with the Blogger OAuth scope.</span>
              <span v-else-if="profilePlatform === 'telegraph'" class="text-xs text-muted">Drafts stay in ContentHub AI. Test the connection before enabling publication.</span>
            </div>
          </form>
      </div>
    </details>
    <UModal v-model:open="telegraphConfirm" title="Create a Telegraph account" :dismissible="!cmsActionBusy">
      <template #body>
        <p class="text-sm text-muted">Create a Telegraph account with the saved profile settings for {{ telegraphTarget?.name }}?</p>
      </template>
      <template #footer>
        <UButton color="neutral" variant="outline" :disabled="cmsActionBusy" @click="telegraphConfirm = false">Cancel</UButton>
        <UButton :loading="cmsActionBusy" @click="createTelegraphAccount">Create account</UButton>
      </template>
    </UModal>
    <div class="grid gap-5 xl:grid-cols-[340px_minmax(0,1fr)]">
      <aside class="min-w-0 space-y-4 self-start rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <!-- Quick Website Keyword Checker (Website Blogs only) -->
        <div
          v-if="isWebsiteScope && websiteId"
          class="space-y-2 rounded-md border border-slate-200 bg-slate-50/70 p-3 dark:border-slate-800 dark:bg-slate-950/50"
        >
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-xs font-semibold text-slate-800 dark:text-slate-100">
              Keyword Usage Checker
            </h3>
            <span class="truncate text-[11px] text-slate-500">{{ selectedWebsiteName }}</span>
          </div>
          <form class="flex gap-1.5" @submit.prevent="runQuickKeywordCheck">
            <UInput
              v-model="quickKeywordQuery"
              size="xs"
              placeholder="Check if keyword is already used..."
              aria-label="Check if keyword is already used on this website"
              class="min-w-0 flex-1"
            />
            <UButton
              type="submit"
              size="xs"
              color="neutral"
              variant="outline"
              :loading="quickKeywordChecking"
              :disabled="!quickKeywordQuery.trim()"
            >
              <Search class="h-3.5 w-3.5" />
            </UButton>
          </form>
          <p v-if="quickKeywordError" class="text-[11px] text-rose-600 dark:text-rose-400">
            {{ quickKeywordError }}
          </p>
          <div
            v-else-if="quickKeywordUsage"
            class="space-y-1.5 rounded border p-2 text-[11px]"
            :class="quickKeywordUsage.already_used
              ? 'border-amber-300 bg-amber-50 text-amber-950 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-100'
              : 'border-emerald-300 bg-emerald-50 text-emerald-950 dark:border-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-100'"
          >
            <div class="flex items-center gap-1.5 font-semibold">
              <AlertTriangle v-if="quickKeywordUsage.already_used" class="h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
              <CheckCircle2 v-else class="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
              <span>
                {{ quickKeywordUsage.already_used
                  ? `Already used (${quickKeywordUsage.match_count} match${quickKeywordUsage.match_count === 1 ? '' : 'es'})`
                  : 'Not yet used on this website' }}
              </span>
            </div>
            <p v-if="quickKeywordUsage.in_planned_bank" class="text-teal-700 dark:text-teal-300">
              Queued in Planned Keywords.
            </p>
            <ul v-if="quickKeywordUsage.matches.length" class="space-y-0.5 pl-4 list-disc">
              <li v-for="(m, idx) in quickKeywordUsage.matches.slice(0, 4)" :key="`${m.source}-${idx}`" class="truncate">
                <span class="font-medium">{{ m.label }}</span><span v-if="m.title">: {{ m.title }}</span>
              </li>
            </ul>
          </div>
        </div>

        <div v-if="isMediumScope" class="space-y-1.5">
          <label class="block text-xs font-medium text-slate-600 dark:text-slate-300">
            Filter by editorial medium
          </label>
          <USelect
            v-model="activeMediumFilter"
            :items="mediumFilterItems"
            size="sm"
            class="w-full"
          />
        </div>

        <div class="flex items-center justify-between gap-2">
          <h2 class="text-sm font-semibold">All websites</h2>
          <UBadge color="neutral" variant="subtle">{{ topicTotal }}</UBadge>
        </div>
        <UTabs
          v-model="topicView"
          :content="false"
          :items="[{ label: 'Pending topics', value: 'pending' }, { label: 'All articles', value: 'articles' }]"
          size="sm"
        />
        <UAlert v-if="topicsError" color="error" title="Could not load topics" :description="topicsError" />
        <p v-else-if="topicsLoading && !topics.length" class="text-sm text-muted">Loading…</p>
        <p v-else-if="!topics.length" class="text-sm text-muted">
          {{ topicView === 'pending' ? 'No pending topics.' : 'No articles yet.' }}
        </p>
        <ul v-else class="max-h-[65vh] space-y-2 overflow-y-auto" :key="`${topicView}-${topicPage}`">
          <li
            v-for="topic in topics"
            :key="topic.id"
            class="relative space-y-1.5 rounded-md border p-3 text-sm break-words"
            :class="selectedArticle?.id === topic.article_id ? 'border-primary-500 bg-primary-50 dark:bg-primary-950/30' : 'border-default hover:border-primary-400'"
          >
            <div class="flex flex-wrap items-center gap-1.5 text-xs text-muted">
              <span class="font-medium">{{ topic.website_name }}</span>
              <UBadge v-if="topic.medium_id" color="info" variant="subtle" size="xs">
                {{ mediumLabel(topic.medium_id) }}
              </UBadge>
              <UBadge v-else-if="topic.weekly_blog" variant="subtle" size="xs">Weekly Blog</UBadge>
            </div>
            <button
              v-if="topic.article_id || topic.status === 'approved'"
              type="button"
              class="block cursor-pointer text-left font-medium after:absolute after:inset-0"
              :disabled="loading || saving || articleLoading || draftSaving"
              @click="openTopic(topic)"
            >
              {{ topic.article_title || topic.title }}
              <span v-if="!topic.article_id" class="mt-1 flex items-center gap-1 text-xs text-primary">
                <Plus class="size-3.5" /> Create article
              </span>
            </button>
            <p v-else class="font-medium">{{ topic.title }}</p>
            <p v-if="topicView === 'pending' && topic.article_title && topic.article_title !== topic.title" class="text-xs text-muted">
              Topic · {{ topic.title }}
            </p>
            <p class="text-xs text-muted">
              <template v-if="topicView === 'pending' && topic.article_status && topic.status !== 'approved' && topic.status !== topic.article_status">
                {{ humanizeCategory(topic.status) }} ·
              </template>
              {{ humanizeCategory(topic.article_status || topic.status) }}<template v-if="topic.focus_keyphrase"> · {{ topic.focus_keyphrase }}</template>
            </p>
            <p v-if="topic.target_publish_at" class="text-xs text-muted">{{ formatDateTime(topic.target_publish_at) }}</p>
            <NuxtLink
              v-if="!topic.article_id && topic.status !== 'approved'"
              :to="{ path: '/keyword-research', query: { website_id: topic.website_id } }"
              class="inline-block text-xs text-primary hover:underline"
            >Review in Keyword Research</NuxtLink>
          </li>
        </ul>
        <UPagination
          v-if="topicTotal > topicPageSize"
          :page="topicPage" :total="topicTotal" :items-per-page="topicPageSize"
          :disabled="topicsLoading" :show-edges="false" :sibling-count="0" size="xs"
          @update:page="loadTopics"
        />
      </aside>

      <section v-if="selectedArticle" class="space-y-4 rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <div class="flex flex-wrap justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="font-semibold">
              {{ isWebsiteScope ? 'Website blog editor' : 'Medium blog editor' }}
            </h2>
            <UBadge color="neutral" variant="subtle" size="xs">{{ selectedWebsiteName }}</UBadge>
            <UBadge
              v-if="isMediumScope && selectedArticleMediumId"
              color="info"
              variant="subtle"
              size="xs"
            >
              {{ mediumLabel(selectedArticleMediumId) }}
            </UBadge>
            <UBadge
              v-else-if="isWebsiteScope"
              color="primary"
              variant="subtle"
              size="xs"
            >
              Website Blog
            </UBadge>
          </div>
          <div class="flex flex-wrap gap-2">
            <label
              v-if="selectedArticle.blog_planner && (needsGenerationReview || !hasArticleBody(selectedArticle) || showRegenerateButton)"
              class="flex items-center gap-2 text-sm"
            >
              Ending section
              <USelect v-model="generationEndingSection" :items="endingSections" :disabled="editorLocked" />
            </label>
            <UButton
              v-if="showSourceRetry || (!awaitingSourceUpdate && !hasArticleBody(selectedArticle) && selectedArticle.status === 'draft')"
              color="neutral"
              variant="outline"
              :disabled="editorLocked || draftDirty || draftSaving"
              @click="generateArticle()"
            >
              <Sparkles class="mr-1 h-4 w-4" /> {{ showSourceRetry ? 'Retry generation' : 'Generate draft (AI)' }}
            </UButton>
            <UButton
              v-if="showRegenerateButton"
              color="neutral"
              variant="outline"
              :disabled="editorLocked || draftSaving"
              @click="regenerateConfirmOpen = true"
            >
              <RefreshCw class="mr-1 h-4 w-4" /> Regenerate article
            </UButton>
            <UButton
              v-if="needsGenerationReview && (selectedArticle.blog_planner || selectedArticle.banned_word_violations?.length)"
              :disabled="editorLocked || draftDirty || draftSaving"
              @click="fixWithAiOpen = true"
            >
              <Sparkles class="mr-1 h-4 w-4" /> Fix with AI
            </UButton>
            <UButton
              v-if="generationActive && !generationJob?.result_summary?.gemini_requests"
              color="neutral"
              variant="outline"
              @click="cancelArticleGeneration"
            >
              <Ban class="mr-1 h-4 w-4" /> Cancel
            </UButton>
            <UButton
              v-if="canRetryGeneration"
              color="neutral"
              variant="outline"
              @click="retryArticleGeneration"
            >
              <RotateCcw class="mr-1 h-4 w-4" /> Retry
            </UButton>
            <UButton color="neutral" variant="outline" @click="validateArticle">SEO checks</UButton>
            <UButton
              v-if="websiteBlog"
              color="neutral" variant="outline" :disabled="!hasArticleBody(selectedArticle)"
              @click="websiteBlogPreviewOpen = true"
            ><Eye class="size-4" /> Preview</UButton>
            <template v-else>
              <UButton color="neutral" variant="outline" @click="downloadExport('markdown')">Markdown</UButton>
              <UButton color="neutral" variant="outline" @click="downloadExport('html')">HTML</UButton>
              <UButton color="neutral" variant="outline" @click="downloadExport('json')">JSON</UButton>
            </template>
            <UButton :loading="draftSaving" :disabled="editorLocked" @click="saveArticle()"><Save class="mr-1 h-4 w-4" /> Save draft</UButton>
            <UButton
              v-if="!awaitingSourceUpdate && (['draft', 'pending_review'].includes(selectedArticle.status) || (needsGenerationReview && hasArticleBody(selectedArticle)))"
              color="neutral"
              variant="outline"
              :disabled="editorLocked || draftSaving"
              @click="websiteBlog ? (websiteBlogApprovalOpen = true) : approveArticle()"
            >
              {{ websiteBlog || !selectedArticle.topic_target_publish_at || !availablePublishProfiles.length ? 'Approve article'
                : Date.parse(selectedArticle.topic_target_publish_at) <= Date.now() ? 'Approve & queue now' : 'Approve & schedule' }}
            </UButton>
            <UButton
              v-if="websiteBlog && websiteBlog.status === 'cancelled'"
              color="error"
              variant="soft"
              :disabled="saving"
              @click="websiteBlogRemoval = 'reject'"
            >
              Delete permanently
            </UButton>
            <UButton
              v-else-if="websiteBlog && websiteBlog.status !== 'published'"
              color="error"
              variant="ghost"
              :disabled="editorLocked || saving || draftSaving"
              @click="websiteBlogRemoval = 'reject'"
            >
              Reject
            </UButton>
            <UButton
              v-else-if="!websiteBlog && selectedArticle.status !== 'published'"
              color="error"
              variant="ghost"
              :disabled="editorLocked || saving || draftSaving"
              @click="editorialRejectOpen = true"
            >
              Reject
            </UButton>
          </div>
        </div>
        <UModal
          v-model:open="websiteBlogPreviewOpen" :title="selectedArticle.title"
          :ui="{ content: 'max-w-4xl', body: 'p-0 sm:p-0' }"
        >
          <template #body>
            <iframe
              title="Article preview" sandbox="" :srcdoc="websiteBlogPreview"
              class="block h-[70vh] w-full bg-white"
            />
          </template>
        </UModal>
        <UModal v-model:open="websiteBlogApprovalOpen" title="Approve website article" :dismissible="!saving">
          <template #body>
            <UFormField label="Publication date and time (Asia/Manila)">
              <UInput v-model="websiteBlogTime" type="datetime-local" step="60" class="w-full" />
            </UFormField>
            <p class="mt-3 text-sm text-muted">Approval queues the current version for this time. If the time has passed, publishing can start immediately. Manual posting keeps the approved draft ready to export.</p>
          </template>
          <template #footer>
            <UButton color="neutral" variant="outline" :disabled="saving" @click="websiteBlogApprovalOpen = false">Cancel</UButton>
            <UButton :loading="saving" :disabled="!websiteBlogTime" @click="approveArticle">Approve</UButton>
          </template>
        </UModal>
        <UModal v-model:open="websiteBlogRescheduleOpen" title="Reschedule website article" :dismissible="!saving">
          <template #body>
            <UFormField label="Publication date and time (Asia/Manila)">
              <UInput v-model="websiteBlogTime" type="datetime-local" step="60" class="w-full" />
            </UFormField>
          </template>
          <template #footer>
            <UButton color="neutral" variant="outline" :disabled="saving" @click="websiteBlogRescheduleOpen = false">Cancel</UButton>
            <UButton :loading="saving" :disabled="!websiteBlogTime" @click="updateWebsiteBlog('reschedule')">Save publication time</UButton>
          </template>
        </UModal>
        <UModal
          v-model:open="websiteBlogRemovalOpen"
          :title="websiteBlogRemoval === 'reject'
            ? (websiteBlog?.status === 'cancelled' ? 'Delete website blog permanently' : 'Reject and delete article')
            : 'Cancel website article'"
          :dismissible="!saving"
        >
          <template #body>
            <p class="text-sm text-muted">
              {{ websiteBlogRemoval === 'reject'
                ? 'This article and its blog slot/topic will be permanently removed, and its keyword and publication slot will become available again.'
                : 'The draft will be archived and its keyword and publication slot will become available again.' }}
            </p>
          </template>
          <template #footer>
            <UButton color="neutral" variant="outline" :disabled="saving" @click="websiteBlogRemoval = null">Keep</UButton>
            <UButton color="error" :loading="saving" @click="websiteBlogRemoval && updateWebsiteBlog(websiteBlogRemoval)">
              {{ websiteBlogRemoval === 'reject'
                ? (websiteBlog?.status === 'cancelled' ? 'Delete permanently' : 'Reject & Remove')
                : 'Cancel article' }}
            </UButton>
          </template>
        </UModal>
        <UModal
          v-model:open="editorialRejectOpen"
          title="Reject and delete article"
          :dismissible="!saving"
        >
          <template #body>
            <p class="text-sm text-muted">
              This article and its editorial topic will be permanently removed, and its keyword and posting slot will become available again.
            </p>
          </template>
          <template #footer>
            <UButton color="neutral" variant="outline" :disabled="saving" @click="editorialRejectOpen = false">Keep draft</UButton>
            <UButton color="error" :loading="saving" @click="rejectEditorialArticle">
              Reject &amp; Remove
            </UButton>
          </template>
        </UModal>
        <UModal v-model:open="fixWithAiOpen" title="Fix this draft with AI" :dismissible="!saving">
          <template #body>
            <p class="text-sm text-muted">
              {{ selectedArticle.blog_planner
                ? 'Authorize one AI request if the draft passes the generation checks.'
                : 'Authorize one AI request to correct the flagged draft.' }}
            </p>
          </template>
          <template #footer>
            <UButton color="neutral" variant="outline" :disabled="saving" @click="fixWithAiOpen = false">Cancel</UButton>
            <UButton :loading="saving" @click="generateArticle('fix-with-ai')">Fix with AI</UButton>
          </template>
        </UModal>
        <UModal v-model:open="regenerateConfirmOpen" title="Regenerate this article" :dismissible="!saving && !draftSaving">
          <template #body>
            <div class="space-y-2 text-sm text-muted">
              <p>
                Generate a fresh AI draft to replace the current article body{{ selectedArticle.blog_planner ? ' using the selected ending section and approved internal links' : '' }}.
              </p>
              <p>
                The previous saved version stays in revision history, and the regenerated article will return to unapproved draft status for review.
              </p>
            </div>
          </template>
          <template #footer>
            <UButton color="neutral" variant="outline" :disabled="saving || draftSaving" @click="regenerateConfirmOpen = false">Cancel</UButton>
            <UButton :loading="saving || draftSaving" @click="generateArticle('regenerate')">Regenerate article</UButton>
          </template>
        </UModal>
        <UAlert
          v-if="awaitingSourceUpdate && !generationActive"
          color="warning"
          title="Awaiting Source Update"
        >
          <template #description>
            <p v-if="websiteBlog?.error_message">{{ websiteBlog.error_message }}</p>
            Refresh the schedule in <NuxtLink to="/content-sources" class="underline">Content Sources</NuxtLink>.
            <template v-if="showSourceRetry">
              Choose Retry generation to recheck the match and use AI only if the draft is eligible.
            </template>
            <template v-else>Review the match and approve the updated post before publishing.</template>
          </template>
        </UAlert>
        <UAlert
          v-if="generationJob && (!awaitingSourceUpdate || generationActive) && (!needsGenerationReview || generationActive || !currentValidationPassed)"
          :color="generationStatusLabel === 'Failed' ? 'error' : generationStatusLabel === 'Needs Review' || generationJob.status === 'deferred' ? 'warning' : generationJob.status === 'completed' ? 'success' : 'neutral'"
          :title="`Article generation · ${generationStatusLabel}`"
          :description="needsGenerationReview && !generationActive && (generationIssues.length || bannedWordViolations.length) ? undefined : generationStatusMessage"
        />
        <div
          v-if="!isMediumScope && generationIssues.length"
          class="rounded-md border border-amber-200 bg-amber-50 p-4 text-sm text-amber-950 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-100"
          aria-live="polite"
        >
          <h3 class="font-medium">Issues to review</h3>
          <ul class="mt-2 list-disc space-y-1 pl-5">
            <li v-for="(issue, index) in generationIssues" :key="index">{{ issue }}</li>
          </ul>
        </div>
        <BannedWordViolations :violations="bannedWordViolations" />
        <div v-if="selectedArticle.generation_missing_information?.length" class="rounded-md border border-slate-200 p-4 text-sm dark:border-slate-800">
          <h3 class="font-medium">Missing research information</h3>
          <ul class="mt-2 list-disc space-y-1 pl-5">
            <li v-for="(detail, index) in selectedArticle.generation_missing_information" :key="index">{{ detail }}</li>
          </ul>
        </div>
        <UAlert v-if="saveError" color="error" title="Draft not saved" :description="saveError" />
        <p v-else class="text-xs text-slate-500" aria-live="polite">
          {{ draftSaving ? 'Saving draft…' : draftDirty ? 'Unsaved changes' : 'All changes saved' }}
        </p>
        <label class="block space-y-1 text-sm">
          <span>{{ selectedArticle.blog_planner ? 'Blog title' : 'Title' }}</span>
          <UInput
            v-model="selectedArticle.title"
            maxlength="500"
            :disabled="editorLocked"
            :color="titleHasBannedWords ? 'warning' : undefined"
            :highlight="titleHasBannedWords"
            :aria-invalid="titleHasBannedWords"
          />
        </label>
        <div class="grid gap-3 md:grid-cols-2">
          <div class="space-y-1.5 text-sm">
            <div class="flex items-center justify-between gap-2">
              <label for="article-focus-keyphrase">Focus keyphrase</label>
              <button
                v-if="isWebsiteScope"
                type="button"
                class="inline-flex items-center gap-1 text-[11px] font-medium text-teal-700 hover:underline disabled:opacity-50 dark:text-teal-300"
                :disabled="articleKeywordChecking || !selectedArticle.focus_keyphrase.trim()"
                @click="runArticleKeywordCheck(true)"
              >
                <Search class="h-3 w-3" />
                {{ articleKeywordChecking ? 'Checking…' : 'Check usage' }}
              </button>
            </div>
            <UInput
              id="article-focus-keyphrase"
              v-model="selectedArticle.focus_keyphrase"
              maxlength="255"
              :disabled="editorLocked || Boolean(websiteBlog)"
              :color="bannedWordSections.has('primary keyword') || (isWebsiteScope && articleKeywordUsage?.already_used) ? 'warning' : undefined"
              :highlight="bannedWordSections.has('primary keyword') || (isWebsiteScope && Boolean(articleKeywordUsage?.already_used))"
              :aria-invalid="bannedWordSections.has('primary keyword')"
            />
            <p v-if="isMediumScope" class="text-[11px] text-slate-500">
              Use a brand-focused keyphrase for this medium blog (e.g. "{{ selectedWebsiteName }} application", "what is new to {{ selectedWebsiteName }}").
            </p>
            <template v-if="isWebsiteScope">
            <p v-if="articleKeywordCheckError" class="text-xs text-rose-600 dark:text-rose-400">
              {{ articleKeywordCheckError }}
            </p>
            <div
              v-else-if="articleKeywordUsage"
              aria-live="polite"
              class="space-y-1 rounded-md border px-2.5 py-2 text-xs"
              :class="articleKeywordUsage.already_used
                ? 'border-amber-300 bg-amber-50 text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100'
                : 'border-emerald-200 bg-emerald-50/80 text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-200'"
            >
              <div class="flex flex-wrap items-center gap-1.5 font-medium">
                <AlertTriangle v-if="articleKeywordUsage.already_used" class="h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
                <CheckCircle2 v-else class="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                <span>
                  {{ articleKeywordUsage.already_used
                    ? `Keyword already used on this website (${articleKeywordUsage.match_count} match${articleKeywordUsage.match_count === 1 ? '' : 'es'})`
                    : 'Keyword not yet used on this website' }}
                </span>
                <UBadge
                  v-if="articleKeywordUsage.in_planned_bank"
                  color="primary"
                  variant="subtle"
                  size="xs"
                >
                  In Planned Keywords
                </UBadge>
              </div>
              <ul v-if="articleKeywordUsage.matches.length" class="list-disc space-y-0.5 pl-4 text-[11px]">
                <li v-for="(match, idx) in articleKeywordUsage.matches.slice(0, 5)" :key="`${match.source}-${idx}`">
                  <span class="font-medium">{{ match.label }}</span>
                  <span v-if="match.title">: {{ match.title }}</span>
                  <span v-if="match.status" class="opacity-75"> ({{ match.status }})</span>
                </li>
              </ul>
            </div>
            </template>
          </div>
          <label class="block space-y-1 text-sm">
            <span>SEO title</span>
            <UInput
              v-model="selectedArticle.seo_title"
              :maxlength="selectedArticle.blog_planner ? 60 : 255"
              :disabled="editorLocked"
              :color="bannedWordSections.has('seo title') ? 'warning' : undefined"
              :highlight="bannedWordSections.has('seo title')"
              :aria-invalid="bannedWordSections.has('seo title')"
            />
          </label>
        </div>
        <label class="block space-y-1 text-sm">
          <span>Meta description</span>
          <UTextarea
            v-model="selectedArticle.meta_description"
            :rows="2"
            maxlength="500"
            :disabled="editorLocked"
            :color="bannedWordSections.has('meta description') ? 'warning' : undefined"
            :highlight="bannedWordSections.has('meta description')"
            :aria-invalid="bannedWordSections.has('meta description')"
          />
        </label>
        <div class="space-y-2">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="text-sm font-medium">Article body (WYSIWYG)</span>
            <div class="flex items-center gap-1 rounded-md border border-slate-200 p-0.5 text-xs dark:border-slate-800">
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded px-2 py-1 font-medium transition-colors"
                :class="editorMode === 'visual' ? 'bg-teal-600 text-white' : 'text-slate-600 hover:text-slate-900 dark:text-slate-300 dark:hover:text-white'"
                @click="setEditorMode('visual')"
              >
                <Eye class="h-3.5 w-3.5" />
                Visual
              </button>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded px-2 py-1 font-medium transition-colors"
                :class="editorMode === 'html' ? 'bg-teal-600 text-white' : 'text-slate-600 hover:text-slate-900 dark:text-slate-300 dark:hover:text-white'"
                @click="setEditorMode('html')"
              >
                <Code2 class="h-3.5 w-3.5" />
                HTML
              </button>
            </div>
          </div>
          <div class="rounded-md border border-slate-200 focus-within:border-teal-500 focus-within:ring-1 focus-within:ring-teal-500/30 dark:border-slate-800">
            <div class="flex flex-wrap items-center gap-1 border-b border-slate-200 bg-slate-50/80 p-2 dark:border-slate-800 dark:bg-slate-950/60">
              <!-- Headings & Paragraph -->
              <UButton
                size="xs"
                :color="editor?.isActive('paragraph') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('paragraph') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Normal paragraph"
                @click="editor?.chain().focus().setParagraph().run()"
              >
                <Pilcrow class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('heading', { level: 1 }) ? 'primary' : 'neutral'"
                :variant="editor?.isActive('heading', { level: 1 }) ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Heading 1"
                @click="editor?.chain().focus().toggleHeading({ level: 1 }).run()"
              >
                <Heading1 class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('heading', { level: 2 }) ? 'primary' : 'neutral'"
                :variant="editor?.isActive('heading', { level: 2 }) ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Heading 2 (Main Section)"
                @click="editor?.chain().focus().toggleHeading({ level: 2 }).run()"
              >
                <Heading2 class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('heading', { level: 3 }) ? 'primary' : 'neutral'"
                :variant="editor?.isActive('heading', { level: 3 }) ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Heading 3 (Subheading)"
                @click="editor?.chain().focus().toggleHeading({ level: 3 }).run()"
              >
                <Heading3 class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('heading', { level: 4 }) ? 'primary' : 'neutral'"
                :variant="editor?.isActive('heading', { level: 4 }) ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Heading 4"
                @click="editor?.chain().focus().toggleHeading({ level: 4 }).run()"
              >
                <Heading4 class="h-3.5 w-3.5" />
              </UButton>

              <span class="mx-1 h-4 w-px bg-slate-200 dark:bg-slate-700" />

              <!-- Inline Formatting -->
              <UButton
                size="xs"
                :color="editor?.isActive('bold') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('bold') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Bold"
                @click="editor?.chain().focus().toggleBold().run()"
              >
                <Bold class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('italic') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('italic') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Italic"
                @click="editor?.chain().focus().toggleItalic().run()"
              >
                <Italic class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('strike') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('strike') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Strikethrough"
                @click="editor?.chain().focus().toggleStrike().run()"
              >
                <Strikethrough class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('code') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('code') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Inline code"
                @click="editor?.chain().focus().toggleCode().run()"
              >
                <Code class="h-3.5 w-3.5" />
              </UButton>

              <span class="mx-1 h-4 w-px bg-slate-200 dark:bg-slate-700" />

              <!-- Lists & Blocks -->
              <UButton
                size="xs"
                :color="editor?.isActive('bulletList') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('bulletList') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Bullet list"
                @click="editor?.chain().focus().toggleBulletList().run()"
              >
                <List class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('orderedList') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('orderedList') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Numbered list"
                @click="editor?.chain().focus().toggleOrderedList().run()"
              >
                <ListOrdered class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                :color="editor?.isActive('blockquote') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('blockquote') ? 'soft' : 'ghost'"
                :disabled="editorLocked || editorMode === 'html'"
                title="Blockquote"
                @click="editor?.chain().focus().toggleBlockquote().run()"
              >
                <Quote class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="editorLocked || editorMode === 'html'"
                title="Horizontal divider"
                @click="editor?.chain().focus().setHorizontalRule().run()"
              >
                <Minus class="h-3.5 w-3.5" />
              </UButton>

              <span class="mx-1 h-4 w-px bg-slate-200 dark:bg-slate-700" />

              <!-- Links, Internal Links & Media -->
              <UButton
                size="xs"
                :color="editor?.isActive('link') ? 'primary' : 'neutral'"
                :variant="editor?.isActive('link') ? 'soft' : 'outline'"
                :disabled="editorLocked"
                title="Insert internal link from approved website pages"
                @click="openLinkModal()"
              >
                <Link2 class="mr-1 h-3.5 w-3.5" />
                Internal Link
              </UButton>
              <UButton
                v-if="editor?.isActive('link')"
                size="xs"
                color="error"
                variant="ghost"
                :disabled="editorLocked || editorMode === 'html'"
                title="Remove link"
                @click="removeActiveLink"
              >
                <Unlink class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="editorLocked"
                title="Insert image"
                @click="openImageModal(false)"
              >
                <ImageIcon class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                v-if="editor?.isActive('image')"
                size="xs"
                color="primary"
                variant="soft"
                :disabled="editorLocked || editorMode === 'html'"
                title="Edit selected image alt text and link"
                @click="openImageModal(true)"
              >
                Edit Image
              </UButton>

              <span class="mx-1 h-4 w-px bg-slate-200 dark:bg-slate-700" />

              <!-- History -->
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="editorLocked || editorMode === 'html' || !editor?.can().undo()"
                title="Undo"
                @click="editor?.chain().focus().undo().run()"
              >
                <Undo2 class="h-3.5 w-3.5" />
              </UButton>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="editorLocked || editorMode === 'html' || !editor?.can().redo()"
                title="Redo"
                @click="editor?.chain().focus().redo().run()"
              >
                <Redo2 class="h-3.5 w-3.5" />
              </UButton>
            </div>

            <EditorContent
              v-show="editorMode === 'visual'"
              :editor="editor"
              class="article-wysiwyg bg-white p-5 dark:bg-slate-900"
            />
            <textarea
              v-if="editorMode === 'html'"
              v-model="selectedArticle.body_html"
              :disabled="editorLocked"
              rows="16"
              spellcheck="false"
              class="block min-h-88 w-full bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-100 focus:outline-none"
              placeholder="<h2>Section heading</h2><p>Write article HTML...</p>"
              @input="selectedArticle.body_markdown = ''"
            />

            <!-- Live Document Structure & Internal Links Bar -->
            <div class="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-slate-50/70 px-3 py-2 text-xs text-slate-600 dark:border-slate-800 dark:bg-slate-950/60 dark:text-slate-300">
              <div class="flex flex-wrap items-center gap-2">
                <span><strong>{{ articleStructure.wordCount }}</strong> words</span>
                <UBadge :color="articleStructure.headingCount > 0 ? 'success' : 'warning'" variant="subtle" size="xs">
                  {{ articleStructure.headingCount }} heading{{ articleStructure.headingCount === 1 ? '' : 's' }}
                </UBadge>
                <UBadge :color="articleStructure.internalLinkCount > 0 ? 'success' : articleStructure.linkCount > 0 ? 'info' : 'warning'" variant="subtle" size="xs">
                  {{ articleStructure.internalLinkCount }} internal / {{ articleStructure.linkCount }} link{{ articleStructure.linkCount === 1 ? '' : 's' }}
                </UBadge>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                <UButton
                  v-if="articleStructure.headingCount === 0"
                  size="xs"
                  color="neutral"
                  variant="outline"
                  :disabled="editorLocked"
                  @click="insertQuickHeading(2)"
                >
                  + Add H2 Heading
                </UButton>
                <UButton
                  v-if="articleStructure.internalLinkCount === 0"
                  size="xs"
                  color="primary"
                  variant="subtle"
                  :disabled="editorLocked"
                  @click="openLinkModal()"
                >
                  + Add Internal Link
                </UButton>
              </div>
            </div>
          </div>

          <!-- Compact Live Headings Outline & Embedded Links Overview -->
          <div
            v-if="articleStructure.headings.length || articleStructure.links.length"
            class="grid gap-3 rounded-md border border-slate-200 bg-slate-50/50 p-3 text-xs dark:border-slate-800 dark:bg-slate-950/40 md:grid-cols-2"
          >
            <div>
              <p class="mb-1.5 font-medium text-slate-700 dark:text-slate-200">
                Headings outline ({{ articleStructure.headings.length }})
              </p>
              <ul v-if="articleStructure.headings.length" class="space-y-1 text-slate-600 dark:text-slate-300">
                <li
                  v-for="(heading, idx) in articleStructure.headings"
                  :key="`${heading.level}-${idx}`"
                  :style="{ paddingLeft: `${Math.max(0, heading.level - 1) * 10}px` }"
                  class="flex items-center gap-1.5"
                >
                  <span class="rounded bg-slate-200 px-1 py-0.5 font-mono text-[10px] font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                    H{{ heading.level }}
                  </span>
                  <span class="truncate">{{ heading.text }}</span>
                </li>
              </ul>
              <p v-else class="text-slate-500">No headings yet — use H2/H3 in the toolbar above.</p>
            </div>
            <div>
              <p class="mb-1.5 font-medium text-slate-700 dark:text-slate-200">
                Links in article ({{ articleStructure.links.length }})
              </p>
              <ul v-if="articleStructure.links.length" class="space-y-1">
                <li
                  v-for="(anchor, idx) in articleStructure.links"
                  :key="`${anchor.href}-${idx}`"
                  class="flex items-center gap-1.5 truncate"
                >
                  <UBadge :color="anchor.internal ? 'success' : 'neutral'" variant="subtle" size="xs">
                    {{ anchor.internal ? 'Internal' : 'External' }}
                  </UBadge>
                  <a
                    :href="anchor.href"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="truncate text-teal-700 underline dark:text-teal-300"
                  >
                    {{ anchor.text }}
                  </a>
                </li>
              </ul>
              <p v-else class="text-slate-500">No links inserted yet — click Internal Link in the toolbar.</p>
            </div>
          </div>
        </div>

        <!-- Insert / Edit Link & Approved Internal Links Modal -->
        <UModal v-model:open="linkModalOpen" title="Insert Link / Internal Link">
          <template #body>
            <div class="max-h-[75vh] space-y-4 overflow-y-auto pr-1 text-xs">
              <div class="space-y-2 rounded-md border border-slate-200 p-3 dark:border-slate-800">
                <div class="flex items-center justify-between gap-2">
                  <p class="font-semibold text-slate-800 dark:text-slate-100">
                    Approved Website Pages (Homepage prioritized first)
                  </p>
                  <span class="text-[11px] text-slate-500">{{ filteredInternalTargets.length }} available</span>
                </div>
                <UInput
                  v-model="linkSearchQuery"
                  size="sm"
                  placeholder="Search approved pages or keywords..."
                />
                <div v-if="loadingInternalTargets" class="py-3 text-center text-slate-500">
                  Loading approved pages...
                </div>
                <div v-else-if="filteredInternalTargets.length" class="max-h-48 divide-y divide-slate-100 overflow-y-auto rounded border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
                  <div
                    v-for="entry in filteredInternalTargets.slice(0, 30)"
                    :key="entry.content_id"
                    class="flex items-center justify-between gap-2 px-2.5 py-2 hover:bg-slate-50 dark:hover:bg-slate-800/50"
                  >
                    <div class="min-w-0 flex-1">
                      <div class="flex items-center gap-1.5">
                        <UBadge v-if="entry.content_type === 'homepage'" color="primary" variant="subtle" size="xs">
                          Homepage
                        </UBadge>
                        <span class="truncate font-medium text-slate-800 dark:text-slate-100">
                          {{ entry.focus_keyphrase || entry.title }}
                        </span>
                      </div>
                      <p class="truncate font-mono text-[10px] text-slate-500">{{ entry.canonical_url }}</p>
                    </div>
                    <div class="flex shrink-0 gap-1">
                      <UButton size="xs" color="neutral" variant="outline" @click="pickApprovedInternalTarget(entry, false)">
                        Fill
                      </UButton>
                      <UButton size="xs" color="primary" variant="soft" @click="pickApprovedInternalTarget(entry, true)">
                        Insert
                      </UButton>
                    </div>
                  </div>
                </div>
                <p v-else class="text-slate-500">
                  No approved backlink-eligible pages found for this website. You can still enter a URL below.
                </p>
              </div>

              <form class="space-y-3" @submit.prevent="applyLinkModal">
                <label class="block space-y-1">
                  <span class="font-medium">Link URL *</span>
                  <UInput v-model="linkUrlInput" type="url" size="sm" placeholder="https://example.com/page" required />
                </label>
                <label class="block space-y-1">
                  <span class="font-medium">Anchor text</span>
                  <UInput v-model="linkTextInput" size="sm" placeholder="Visible clickable text (optional if text is selected)" />
                </label>
                <div class="flex items-center justify-between gap-2 pt-1">
                  <div>
                    <UButton
                      v-if="editor?.isActive('link')"
                      type="button"
                      size="xs"
                      color="error"
                      variant="outline"
                      @click="removeActiveLink"
                    >
                      Remove link
                    </UButton>
                  </div>
                  <div class="flex gap-2">
                    <UButton type="button" size="xs" color="neutral" variant="outline" @click="linkModalOpen = false">
                      Cancel
                    </UButton>
                    <UButton type="submit" size="xs" color="primary">
                      Apply Link
                    </UButton>
                  </div>
                </div>
              </form>
            </div>
          </template>
        </UModal>

        <!-- Insert / Edit Image Modal -->
        <UModal v-model:open="imageModalOpen" :title="editingSelectedImage ? 'Edit Image' : 'Insert Image'">
          <template #body>
            <div class="space-y-4 text-xs">
              <div
                v-if="canUseEditorialAiImages && !editingSelectedImage"
                class="space-y-2 rounded-md border border-slate-200 bg-slate-50/80 p-3 dark:border-slate-800 dark:bg-slate-950/50"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-medium text-slate-900 dark:text-slate-100">Generate with AI Image Generator</span>
                  <UBadge color="info" variant="subtle" size="xs">Editorial Medium</UBadge>
                </div>
                <label class="block space-y-1">
                  <span class="font-medium">Image prompt (optional)</span>
                  <UTextarea
                    v-model="inlineImagePrompt"
                    :rows="2"
                    maxlength="1500"
                    size="sm"
                    placeholder="Optional visual description (defaults to the article title)"
                  />
                </label>
                <div class="flex justify-end">
                  <UButton
                    type="button"
                    size="xs"
                    color="primary"
                    :loading="generatingInlineImage"
                    :disabled="generatingInlineImage || editorLocked"
                    @click="generateAndInsertInlineImage"
                  >
                    <Sparkles class="mr-1 h-3.5 w-3.5" />
                    Generate &amp; Insert
                  </UButton>
                </div>
              </div>
              <form class="space-y-3" @submit.prevent="applyImageModal">
                <label class="block space-y-1">
                  <span class="font-medium">Image URL *</span>
                  <UInput v-model="imageUrlInput" size="sm" placeholder="https://example.com/image.jpg" required />
                </label>
                <label class="block space-y-1">
                  <span class="font-medium">Alternative text (alt)</span>
                  <UInput v-model="imageAltInput" size="sm" placeholder="Short description of the image" />
                </label>
                <label class="block space-y-1">
                  <span class="font-medium">Link URL (optional)</span>
                  <UInput v-model="imageLinkInput" size="sm" placeholder="https://example.com/target-page" />
                </label>
                <div class="flex justify-end gap-2 pt-1">
                  <UButton type="button" size="xs" color="neutral" variant="outline" @click="imageModalOpen = false">
                    Cancel
                  </UButton>
                  <UButton type="submit" size="xs" color="primary">
                    {{ editingSelectedImage ? 'Save Image' : 'Insert Image' }}
                  </UButton>
                </div>
              </form>
            </div>
          </template>
        </UModal>
        <div v-if="validation" class="rounded-md border border-slate-200 p-4 dark:border-slate-800">
          <div class="mb-2 flex items-center justify-between">
            <h3 class="font-medium">SEO checklist</h3>
            <UBadge color="neutral">{{ validation.score }} · {{ validation.word_count }} words</UBadge>
          </div>
          <p class="mb-3 text-xs text-slate-500">{{ validation.score_disclaimer }}</p>
          <ul class="space-y-2 text-sm">
            <li v-for="check in validation.checks" :key="check.name" class="flex gap-2">
              <Check class="mt-0.5 h-4 w-4 shrink-0" />
              <span><strong>{{ check.name }}</strong> — {{ check.message }}</span>
            </li>
          </ul>
        </div>
        <details v-if="revisions.length" class="rounded-md border border-slate-200 p-4 dark:border-slate-800">
          <summary class="cursor-pointer text-sm font-medium">Revision history ({{ revisions.length }})</summary>
          <ul class="mt-2 space-y-1 text-xs text-slate-500">
            <li v-for="revision in revisions" :key="revision.id">
              Revision {{ revision.revision_number }} · {{ revision.change_note || 'Saved revision' }}
            </li>
          </ul>
        </details>
        <BlogGenerationLinks
          v-if="selectedArticle.blog_planner"
          :key="selectedArticle.id"
          :article-id="selectedArticle.id"
          :website-id="selectedArticle.website_id"
          :disabled="editorLocked"
          :save-disabled="draftDirty || draftSaving"
          :can-replace="!['approved', 'scheduled', 'published', 'archived'].includes(selectedArticle.status)"
          :generation-active="generationActive"
          @insert="insertLink"
          @saved="refreshAfterReplacementLinks"
          @saving="generationLinksSaving = $event"
        />
        <section v-else class="space-y-3 rounded-md border border-slate-200 p-4 dark:border-slate-800">
          <div class="flex items-center justify-between gap-3">
            <h3 class="text-sm font-medium">Internal links</h3>
            <UButton size="xs" color="neutral" variant="outline" :disabled="saving" @click="recommendLinks">
              Recommend from approved keywords
            </UButton>
          </div>
          <ul v-if="links.length" class="space-y-1 text-xs">
            <li v-for="link in links" :key="link.id">
              <a :href="link.target_url" target="_blank" rel="noopener noreferrer" class="underline">{{ link.anchor_text }}</a>
              <span class="ml-1 text-slate-500">· {{ link.status }} · {{ link.target_url }}</span>
              <UButton size="xs" color="neutral" variant="ghost" :disabled="editorLocked" @click="insertLink(link)">
                Insert link
              </UButton>
            </li>
          </ul>
          <p v-else class="text-xs text-slate-500">No internal-link recommendations yet.</p>
        </section>
        <section class="space-y-3 rounded-md border border-slate-200 p-4 dark:border-slate-800">
          <h3 class="text-sm font-medium">Research sources</h3>
          <form class="grid gap-2 md:grid-cols-[1fr_1fr_auto]" @submit.prevent="addSource">
            <UInput v-model="sourceUrl" type="url" placeholder="Reference URL (optional)" />
            <UInput v-model="sourceNotes" placeholder="Reference notes (optional)" />
            <UButton type="submit" color="neutral" variant="outline" :disabled="saving">Add source</UButton>
          </form>
          <ul v-if="sources.length" class="space-y-2 text-xs">
            <li v-for="source in sources" :key="source.id">
              <a v-if="source.source_url" :href="source.source_url" target="_blank" rel="noopener noreferrer" class="underline">
                {{ source.title || source.source_url }}
              </a>
              <span v-else>{{ source.title || 'Editorial notes' }}</span>
              <span v-if="source.publisher" class="ml-1 text-slate-500">· {{ source.publisher }}</span>
              <span v-if="source.retrieved_at" class="ml-1 text-slate-500">· Retrieved {{ formatDateTime(source.retrieved_at) }}</span>
            </li>
          </ul>
        </section>
        <section class="space-y-4 rounded-md border border-slate-200 p-4 dark:border-slate-800">
          <div v-if="websiteBlog" class="space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h3 class="text-sm font-medium">Website publication</h3>
              <UBadge variant="soft">{{ humanizeCategory(websiteBlog.status) }}</UBadge>
            </div>
            <p v-if="websiteBlog.error_message" class="text-sm text-muted">{{ websiteBlog.error_message }}</p>
            <dl class="flex flex-wrap gap-x-6 gap-y-2 text-xs">
              <div><dt class="text-muted">Planned</dt><dd>{{ formatDateTime(websiteBlog.planned_at) }}</dd></div>
              <div v-if="websiteBlog.scheduled_at"><dt class="text-muted">Scheduled</dt><dd>{{ formatDateTime(websiteBlog.scheduled_at) }}</dd></div>
              <div v-if="websiteBlog.actual_published_at"><dt class="text-muted">Published</dt><dd>{{ formatDateTime(websiteBlog.actual_published_at) }}</dd></div>
            </dl>
            <div v-if="!['published', 'cancelled'].includes(websiteBlog.status)" class="flex flex-wrap items-center gap-2">
              <UButton color="neutral" variant="outline" :disabled="editorLocked || draftSaving"
                @click="websiteBlogRescheduleOpen = true">Reschedule</UButton>
              <UButton
                v-if="websiteBlog.status === 'ready_for_manual_posting'"
                color="neutral" variant="outline" :disabled="editorLocked || draftDirty || draftSaving" @click="downloadApprovedBlog"
              >Export Markdown</UButton>
              <UButton
                v-if="['draft', 'pending_review', 'needs_review'].includes(selectedArticle.status)"
                color="error" variant="ghost" :disabled="editorLocked" @click="websiteBlogRemoval = 'reject'"
              >Reject</UButton>
              <UButton
                color="error" variant="ghost" :disabled="editorLocked" @click="websiteBlogRemoval = 'cancel'"
              >Cancel article</UButton>
            </div>
            <div v-else-if="websiteBlog.status === 'cancelled'" class="flex flex-wrap items-center gap-2">
              <UButton
                color="error"
                variant="soft"
                :disabled="saving"
                @click="websiteBlogRemoval = 'reject'"
              >
                Delete permanently
              </UButton>
            </div>
          </div>
          <div v-else>
            <h3 class="text-sm font-medium">
              {{ isWebsiteScope ? 'Website CMS publishing' : 'Medium publishing' }}
            </h3>
            <p v-if="!isWebsiteScope" class="mt-1 text-xs text-slate-600 dark:text-slate-400">
              Planned post date:
              <strong class="font-medium text-slate-900 dark:text-slate-100">
                {{ selectedArticle.topic_target_publish_at ? formatDateTime(selectedArticle.topic_target_publish_at) : 'Unscheduled' }}
              </strong>
            </p>
            <button type="button" class="text-xs text-primary underline" @click="mediumSettingsOpen = true">
              {{ isWebsiteScope ? 'Manage website CMS profiles above' : 'Manage medium publishing profiles above' }}
            </button>
          </div>
          <div
            v-if="!websiteBlog && canUseEditorialAiImages"
            class="space-y-3 border-t border-slate-200 pt-3 dark:border-slate-800"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h4 class="text-sm font-medium">Featured image for posting</h4>
                <p class="text-xs text-muted">
                  Generate a featured image using the AI Image Generator for this editorial medium article.
                </p>
              </div>
              <UButton
                v-if="articleFeaturedImageUrl || wordpressFeaturedImage"
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="editorLocked || generatingPostingImage"
                @click="clearPostingFeaturedImage"
              >
                <Trash2 class="mr-1 h-3.5 w-3.5" />
                Clear featured image
              </UButton>
            </div>
            <div class="flex flex-wrap items-end gap-2">
              <label class="min-w-60 flex-1 space-y-1 text-xs">
                <span>AI image prompt (optional)</span>
                <UInput
                  v-model="postingImagePrompt"
                  size="sm"
                  maxlength="1500"
                  :disabled="generatingPostingImage || editorLocked || ['published', 'archived'].includes(selectedArticle.status)"
                  placeholder="Optional visual prompt (defaults to the article title and focus keyphrase)"
                />
              </label>
              <UButton
                color="neutral"
                variant="outline"
                :loading="generatingPostingImage"
                :disabled="generatingPostingImage || editorLocked || ['published', 'archived'].includes(selectedArticle.status)"
                @click="generatePostingImage"
              >
                <Sparkles class="mr-1 h-4 w-4" />
                {{ articleFeaturedImageUrl ? 'Regenerate image (AI)' : 'Generate image (AI)' }}
              </UButton>
            </div>
            <div
              v-if="wordpressFeaturedImage?.url || articleFeaturedImageUrl"
              class="flex flex-wrap items-center gap-3 rounded-md border border-slate-200 bg-slate-50/70 p-2.5 text-xs dark:border-slate-800 dark:bg-slate-950/50"
            >
              <img
                :src="wordpressFeaturedImage?.url || articleFeaturedImageUrl || ''"
                :alt="`Featured image for ${selectedArticle.title}`"
                class="h-16 w-24 rounded border border-slate-200 object-cover dark:border-slate-700"
              >
              <div class="min-w-0 space-y-1">
                <p class="font-medium text-slate-800 dark:text-slate-200">
                  {{ wordpressFeaturedImage
                    ? `Uploaded WordPress.com media ID ${wordpressFeaturedImage.id}`
                    : `AI featured image #${selectedArticle.featured_media_id}` }}
                </p>
                <a
                  :href="wordpressFeaturedImage?.url || articleFeaturedImageUrl || ''"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-block text-primary underline"
                >
                  Open full image
                </a>
              </div>
            </div>
          </div>
          <div v-if="!websiteBlog" class="flex flex-wrap items-end gap-2 border-t border-slate-200 pt-3 dark:border-slate-800">
            <label v-if="!isMediumScope || availablePublishProfiles.length" class="min-w-56 flex-1 space-y-1 text-sm">
              <span>Publish to</span>
              <USelect
                v-model="publishProfileId"
                :items="availablePublishProfiles.map(profile => ({ label: `${profile.name} (${profile.platform})`, value: profile.id }))"
                :placeholder="isWebsiteScope ? 'Choose an enabled website CMS profile' : 'Choose an enabled medium profile'"
              />
            </label>
            <template v-else>
              <label class="min-w-56 flex-1 space-y-1 text-sm">
                <span>Publish to (select medium)</span>
                <USelect
                  v-model="selectedPostingMediumId"
                  :items="selectablePostingMediumItems"
                  :disabled="reassigningMedium || saving || ['published', 'archived'].includes(selectedArticle.status) || activePublicationForSelectedProfile"
                  placeholder="Choose which editorial medium to post to"
                />
              </label>
              <UButton
                color="primary"
                variant="soft"
                :loading="reassigningMedium"
                :disabled="!selectedPostingMediumId || reassigningMedium || saving || ['published', 'archived'].includes(selectedArticle.status) || activePublicationForSelectedProfile"
                @click="assignPostingMedium"
              >
                Use medium
              </UButton>
            </template>
            <label v-if="publishPlatform !== 'telegraph'" class="space-y-1 text-sm">
              <span>CMS status</span>
              <USelect
                v-model="requestedPublishStatus"
                :items="publishPlatform === 'wordpress_com'
                  ? [
                      { label: 'Draft', value: 'draft' },
                      { label: 'Publish now', value: 'publish' },
                      { label: 'Schedule natively', value: 'schedule' },
                    ]
                  : [
                      { label: 'Draft', value: 'draft' },
                      { label: 'Publish', value: 'publish' },
                    ]"
              />
            </label>
            <label
              v-if="publishPlatform === 'wordpress_com' && requestedPublishStatus === 'schedule'"
              class="space-y-1 text-sm"
            >
              <span>Publish at (Asia/Manila)</span>
              <UInput v-model="scheduledPublishAt" type="datetime-local" step="60" />
            </label>
            <label v-if="publishPlatform === 'wordpress_com'" class="min-w-56 flex-1 space-y-1 text-sm">
              <span>Featured image (optional)</span>
              <input
                type="file"
                accept="image/jpeg,image/png,image/gif,image/webp"
                class="block w-full text-xs"
                :disabled="uploadingWordPressImage || !publishProfile?.medium_id"
                @change="uploadWordPressFeaturedImage"
              >
              <span v-if="wordpressFeaturedImage" class="block text-xs text-muted">
                Uploaded media ID {{ wordpressFeaturedImage.id }}
                <a
                  v-if="wordpressFeaturedImage.url"
                  :href="wordpressFeaturedImage.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="ml-1 underline"
                >View image</a>
              </span>
            </label>
            <UButton
              :disabled="saving || selectedArticle.status !== 'approved' || !publishProfileId
                || activePublicationForSelectedProfile
                || (requestedPublishStatus === 'schedule' && (!scheduledPublishAt || publishPlatform !== 'wordpress_com'))"
              @click="publishArticle"
            >
              <Send class="mr-1 h-4 w-4" />
              {{ activePublicationForSelectedProfile && isScheduledPublicationJob(publicationJob)
                ? 'Scheduled for automatic publish'
                : activePublicationForSelectedProfile
                  ? 'Publication queued'
                  : publishPlatform === 'telegraph'
                    ? 'Queue public Telegraph page'
                    : requestedPublishStatus === 'schedule'
                      ? 'Schedule in WordPress.com'
                      : 'Queue publish' }}
            </UButton>
            <p v-if="!availablePublishProfiles.length" class="w-full text-xs text-amber-700 dark:text-amber-300">
              <template v-if="isMediumScope">
                <template v-if="selectablePostingMediumItems.length">
                  No enabled publishing profile found for this article’s current medium. Select an editorial medium above and click <strong>Use medium</strong>, or enable its profile in Medium Publishing Profiles.
                </template>
                <template v-else>
                  No active editorial mediums found yet. Create an Editorial Medium in Mediums first.
                </template>
              </template>
              <template v-else>
                No enabled website CMS profile yet. Add, test, and enable a WordPress or Blogger profile in Website CMS Profiles above.
              </template>
            </p>
          </div>
          <UAlert
            v-if="publicationJob && ['queued', 'processing', 'verification_required'].includes(publicationJob.status)"
            :color="publicationJob.status === 'verification_required' ? 'warning' : 'info'"
            :title="publicationJob.status === 'verification_required'
              ? 'Verify CMS before retrying'
              : websiteBlog && publicationJob.status === 'queued'
                ? 'Scheduled website publication'
                : isScheduledPublicationJob(publicationJob)
                  ? 'Scheduled for automatic publication'
                  : 'Publication job running'"
            :description="publicationJob.error_message
              || (isScheduledPublicationJob(publicationJob) && scheduledPublicationAt(publicationJob)
                ? `Job #${publicationJob.id} · Automation will publish automatically at ${formatDateTime(scheduledPublicationAt(publicationJob))}`
                : `Job #${publicationJob.id} · ${publicationJob.status}`)"
          />
          <UButton
            v-if="publicationJob?.status === 'failed'"
            size="xs"
            color="neutral"
            variant="outline"
            @click="retryArticlePublication"
          >
            <RotateCcw class="mr-1 h-4 w-4" /> Retry publication
          </UButton>
        </section>
        <section class="space-y-3 rounded-md border border-slate-200 p-4 dark:border-slate-800">
          <h3 class="text-sm font-medium">Publication history</h3>
          <form v-if="!websiteBlog || websiteBlog.status === 'ready_for_manual_posting'"
            class="flex flex-wrap gap-2" @submit.prevent="recordManualPublication">
            <UInput v-model="publishedUrl" type="url" required placeholder="Actual published article URL" class="min-w-60 flex-1" />
            <UButton type="submit" color="neutral" variant="outline" :disabled="saving">Record URL</UButton>
          </form>
          <p v-if="!websiteBlog || websiteBlog.status === 'ready_for_manual_posting'" class="text-xs text-slate-500">The recorded URL is confirmed by the administrator.</p>
          <ul v-if="publications.length" class="space-y-2 text-xs">
            <li
              v-for="publication in publications"
              :key="publication.id"
              class="space-y-1 rounded-md border border-slate-200 p-2.5 dark:border-slate-800"
            >
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-1.5">
                  <UBadge size="xs" variant="soft" :color="publicationStatusColor(publication.status)">
                    {{ humanizeCategory(publication.status) }}
                  </UBadge>
                  <span class="font-medium">{{ humanizeCategory(publication.platform) }}</span>
                  <span v-if="publication.publication_type" class="text-slate-500">
                    · {{ humanizeCategory(publication.publication_type) }}
                  </span>
                  <span class="text-slate-500">
                    · {{ publication.api_verified ? 'API verified' : 'Admin reported' }}
                  </span>
                </div>
                <UButton
                  v-if="publication.platform === 'wordpress_com' && ['scheduled', 'reconciliation_required'].includes(publication.status)"
                  size="xs"
                  color="neutral"
                  variant="outline"
                  :loading="reconcilingRecordId === publication.id"
                  @click="reconcileWordPressPublication(publication)"
                >
                  {{ publication.status === 'reconciliation_required' ? 'Reconcile' : 'Sync status' }}
                </UButton>
              </div>
              <div class="flex flex-wrap gap-x-3 gap-y-0.5 text-slate-500">
                <span v-if="publication.wordpress_site_id">Site ID: <span class="font-mono">{{ publication.wordpress_site_id }}</span></span>
                <span v-if="publication.external_id">Post ID: <span class="font-mono">{{ publication.external_id }}</span></span>
                <span v-if="publication.scheduled_at">Scheduled: {{ formatDateTime(publication.scheduled_at) }}</span>
                <span v-if="publication.published_at">Published: {{ formatDateTime(publication.published_at) }}</span>
                <span v-if="publication.retry_count > 0">Retries: {{ publication.retry_count }}</span>
              </div>
              <div v-if="publication.published_url">
                <a :href="publication.published_url" target="_blank" rel="noopener noreferrer" class="text-primary underline break-all">
                  {{ publication.published_url }}
                </a>
              </div>
              <p v-if="publication.error_message" class="text-error">
                {{ publication.error_message }}
              </p>
              <p
                v-for="(warning, idx) in (publication.response_json?.metadata_warnings ?? [])"
                :key="idx"
                class="text-amber-600 dark:text-amber-400"
              >
                {{ warning }}
              </p>
            </li>
          </ul>
        </section>
      </section>
      <section v-else class="self-start rounded-lg border border-dashed border-slate-300 p-10 text-center text-sm text-slate-500 dark:border-slate-700">
        {{ loading || articleLoading ? 'Loading editor…' : 'Open a draft or choose an approved topic to start writing.' }}
      </section>
    </div>
  </div>
</template>
