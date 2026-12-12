<script setup lang="ts">
import { ExternalLink, Plus, RefreshCw } from 'lucide-vue-next'
import type {
  Medium,
  MediumCategory,
  MediumInput,
  MediumPlatform,
  TelegraphMediumConfig,
} from '~/types/mediums'
import { formatAccountPostingLimit, mediumCategories, publicHttpLink } from '~/utils/mediums'
import { extractErrorMessage } from '~/utils/format'

const api = useMediumsApi()
const route = useRoute()
const router = useRouter()
const sites = useUiStore()
const toast = useToast()
const categories = { all: 'All', ...mediumCategories } as const
const initialCategory = String(route.query.category ?? '')
const initialMediumIdRaw = Number(route.query.medium_id)
const initialPublishedMediumId = Number.isSafeInteger(initialMediumIdRaw) && initialMediumIdRaw > 0
  ? initialMediumIdRaw
  : null
const activeView = ref<'accounts' | 'published'>(route.query.tab === 'published' ? 'published' : 'accounts')
const category = ref<MediumCategory | 'all'>(
  initialCategory in mediumCategories ? initialCategory as MediumCategory : 'all',
)
const search = ref('')
const appliedSearch = ref('')
const website = ref<number | null>(null)
const status = ref<'all' | 'active' | 'disabled' | 'archived'>('all')

const mediums = ref<Medium[]>([])
const allMediums = ref<Medium[]>([])
const platforms = ref<MediumPlatform[]>([])
const loading = ref(false)
const error = ref('')
const editorOpen = ref(false)
const platformsOpen = ref(false)
const targetsOpen = ref(false)
const manualOpen = ref(false)
const publishedOpen = ref(false)
const editing = ref<Medium | null>(null)
const selected = ref<Medium | null>(null)
const archiveTarget = ref<Medium | null>(null)
const archiveOpen = ref(false)
const saving = ref(false)
const telegraphBusy = ref(false)
const saveError = ref('')
let version = 0
let saveVersion = 0

const activeWebsites = computed(() => sites.websitesCatalog.filter(site => site.status === 'active'))
const totalPublishedCount = computed(() =>
  allMediums.value.reduce((sum, item) => sum + (item.published_count ?? 0), 0),
)

function setActiveView(next: 'accounts' | 'published') {
  activeView.value = next
  const query = { ...route.query }
  if (next === 'published') query.tab = 'published'
  else delete query.tab
  void router.replace({ query })
}

function openPublished(medium: Medium) {
  selected.value = medium
  publishedOpen.value = true
}

async function loadAllMediumsCatalog() {
  try {
    allMediums.value = (await api.list({ include_archived: false })).items
  }
  catch {
    // Keep existing list if catalog refresh fails transiently.
  }
}

async function loadMediums() {
  const current = ++version
  loading.value = true
  error.value = ''
  try {
    const { items } = await api.list({
      category: category.value === 'all' ? undefined : category.value,
      search: appliedSearch.value || undefined,
      website_id: website.value ?? undefined,
      include_archived: status.value === 'archived',
      is_active: status.value === 'active' ? true : status.value === 'disabled' ? false : undefined,
    })
    if (current !== version) return
    mediums.value = items.filter(medium => status.value === 'archived' ? medium.is_archived : !medium.is_archived)
    if (
      category.value === 'all'
      && !appliedSearch.value
      && website.value === null
      && status.value === 'all'
    ) {
      allMediums.value = mediums.value
    }
  }
  catch (err) {
    if (current === version) error.value = extractErrorMessage(err, 'Could not load mediums.')
  }
  finally {
    if (current === version) loading.value = false
  }
}

async function loadPlatforms() {
  try {
    platforms.value = (await api.platforms()).items
  }
  catch (err) {
    toast.add({ title: 'Could not load platforms', description: extractErrorMessage(err), color: 'error' })
  }
}

function openEditor(medium: Medium | null = null) {
  editing.value = medium
  saveError.value = ''
  editorOpen.value = true
}

function closeEditor() {
  saveVersion++
  saving.value = false
  editorOpen.value = false
  editing.value = null
  saveError.value = ''
}

async function saveMedium(
  input: MediumInput,
  telegraph?: { config: TelegraphMediumConfig; createAccountIfMissing: boolean },
) {
  const currentSaveVersion = ++saveVersion
  saving.value = true
  saveError.value = ''
  let savedMedium: Medium | null = null
  try {
    savedMedium = await api.save(editing.value?.id ?? null, input)
    if (telegraph) {
      let updated = await api.saveTelegraph(savedMedium.id, {
        ...telegraph.config,
        ...(telegraph.createAccountIfMissing ? { auto_publish_enabled: false } : {}),
      })
      if (telegraph.createAccountIfMissing && !updated.telegraph?.has_credentials) {
        updated = await api.createTelegraphAccount(savedMedium.id)
        if (telegraph.config.auto_publish_enabled) {
          updated = await api.saveTelegraph(savedMedium.id, {
            enabled: true,
            auto_publish_enabled: true,
          })
        }
      }
      savedMedium = updated
    }
    if (currentSaveVersion !== saveVersion) return
    const wasEditing = Boolean(editing.value)
    mediums.value = wasEditing
      ? mediums.value.map(item => item.id === savedMedium!.id ? savedMedium! : item)
      : [savedMedium, ...mediums.value]
    saving.value = false
    editorOpen.value = false
    editing.value = null
    toast.add({
      title: savedMedium?.telegraph?.auto_publish_enabled ? 'Telegraph auto-publish ready' : 'Medium saved',
      color: 'success',
    })
    await loadMediums()
  }
  catch (err) {
    if (currentSaveVersion !== saveVersion) return
    if (savedMedium && !editing.value) {
      editing.value = savedMedium
      await loadMediums()
    }
    saveError.value = extractErrorMessage(err, 'Could not save this medium.')
  }
  finally {
    if (currentSaveVersion === saveVersion) {
      saving.value = false
    }
  }
}

async function runTelegraphAction(action: 'create-account' | 'test', mediumId: number) {
  if (telegraphBusy.value) return
  telegraphBusy.value = true
  saveError.value = ''
  try {
    const updated = action === 'create-account'
      ? await api.createTelegraphAccount(mediumId)
      : await api.testTelegraph(mediumId)
    updateSelected(updated)
    if (editing.value?.id === updated.id) editing.value = updated
    toast.add({
      title: action === 'create-account' ? 'Telegraph account created & verified' : 'Telegraph connection verified',
      color: 'success',
    })
  }
  catch (err) {
    const msg = extractErrorMessage(err, 'Telegraph request failed.')
    if (editorOpen.value) saveError.value = msg
    toast.add({ title: 'Telegraph check failed', description: msg, color: 'error' })
  }
  finally {
    telegraphBusy.value = false
  }
}

async function toggleTelegraphAutoPublish(medium: Medium) {
  if (telegraphBusy.value) return
  const currentAuto = Boolean(medium.telegraph?.auto_publish_enabled)
  telegraphBusy.value = true
  try {
    const updated = await api.saveTelegraph(medium.id, {
      enabled: !currentAuto ? true : medium.telegraph?.enabled,
      auto_publish_enabled: !currentAuto,
    })
    updateSelected(updated)
    toast.add({
      title: updated.telegraph?.auto_publish_enabled ? 'Telegraph auto-publish enabled' : 'Telegraph auto-publish paused',
      color: 'success',
    })
  }
  catch (err) {
    toast.add({
      title: 'Could not update Telegraph auto-publish',
      description: extractErrorMessage(err, 'Create or test the Telegraph account first.'),
      color: 'error',
    })
  }
  finally {
    telegraphBusy.value = false
  }
}

async function toggleMedium(medium: Medium) {
  saving.value = true
  try {
    await api.save(medium.id, { is_active: !medium.is_active })
    await loadMediums()
  }
  catch (err) {
    toast.add({ title: 'Medium was not updated', description: extractErrorMessage(err), color: 'error' })
  }
  finally {
    saving.value = false
  }
}

async function archiveMedium() {
  const medium = archiveTarget.value
  if (!medium) return
  saving.value = true
  try {
    await api.archive(medium.id)
    archiveOpen.value = false
    await loadMediums()
    toast.add({ title: 'Medium archived', color: 'success' })
  }
  catch (err) {
    toast.add({ title: 'Medium could not be archived', description: extractErrorMessage(err), color: 'error' })
  }
  finally {
    saving.value = false
  }
}

function updateSelected(medium: Medium) {
  selected.value = medium
  mediums.value = mediums.value.map(item => item.id === medium.id ? medium : item)
}

function handlePlatformCreated(platform: MediumPlatform) {
  if (!platforms.value.some(item => item.id === platform.id)) {
    platforms.value = [...platforms.value, platform]
  }
}

watch([category, appliedSearch, website, status], () => void loadMediums())
onMounted(() => {
  void loadMediums()
  if (category.value !== 'all') void loadAllMediumsCatalog()
  void loadPlatforms()
  if (!sites.filtersLoaded) void sites.refreshGlobalSelectors()
})
</script>

<template>
  <div class="space-y-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold">Mediums</h1>
        <p class="mt-1 text-sm text-muted">Manage destination accounts, website assignments, and posting limits.</p>
      </div>
      <div class="flex gap-2">
        <UButton color="neutral" variant="outline" size="sm" @click="platformsOpen = true">Manage platforms</UButton>
        <UButton size="sm" @click="openEditor()"><Plus class="h-4 w-4" /> Add medium</UButton>
      </div>
    </header>

    <nav aria-label="Mediums views" class="flex flex-wrap gap-2 border-b border-default pb-2">
      <UButton
        size="sm"
        :aria-pressed="activeView === 'accounts'"
        :color="activeView === 'accounts' ? 'primary' : 'neutral'"
        :variant="activeView === 'accounts' ? 'soft' : 'ghost'"
        @click="setActiveView('accounts')"
      >
        Medium Accounts
      </UButton>
      <UButton
        size="sm"
        :aria-pressed="activeView === 'published'"
        :color="activeView === 'published' ? 'primary' : 'neutral'"
        :variant="activeView === 'published' ? 'soft' : 'ghost'"
        @click="setActiveView('published')"
      >
        Published Articles &amp; Posts
        <UBadge v-if="totalPublishedCount > 0" color="primary" variant="subtle" size="xs" class="ml-1">
          {{ totalPublishedCount }}
        </UBadge>
      </UButton>
    </nav>

    <MediumPublishedList
      v-if="activeView === 'published'"
      :mediums="allMediums"
      :initial-category="category"
      :initial-medium-id="initialPublishedMediumId"
      :initial-website-id="website"
    />

    <template v-else>
    <div class="space-y-3 border-b border-default pb-3">
      <nav aria-label="Medium category" class="flex flex-wrap gap-1.5">
        <UButton
          v-for="(label, value) in categories"
          :key="value"
          size="sm"
          :aria-pressed="category === value"
          :color="category === value ? 'primary' : 'neutral'"
          :variant="category === value ? 'soft' : 'ghost'"
          @click="category = value"
        >
          {{ label }}
        </UButton>
      </nav>
      <form class="flex flex-wrap items-end gap-2" @submit.prevent="appliedSearch = search.trim()">
        <label class="min-w-44 flex-1 space-y-1 text-xs">
          <span>Search mediums</span>
          <UInput v-model="search" type="search" maxlength="120" placeholder="Account name or platform" class="w-full" />
        </label>
        <label class="space-y-1 text-xs">
          <span>Website</span>
          <select v-model="website" class="block h-8 rounded-md border border-default bg-default px-2">
            <option :value="null">All websites</option>
            <option v-for="site in sites.websitesCatalog" :key="site.id" :value="site.id">{{ site.name }}</option>
          </select>
        </label>
        <label class="space-y-1 text-xs">
          <span>Status</span>
          <select v-model="status" class="block h-8 rounded-md border border-default bg-default px-2">
            <option value="all">All active and disabled</option>
            <option value="active">Active</option>
            <option value="disabled">Disabled</option>
            <option value="archived">Archived</option>
          </select>
        </label>
        <UButton type="submit" color="neutral" variant="outline" size="sm">Search</UButton>
        <UButton type="button" color="neutral" variant="ghost" size="sm" aria-label="Refresh mediums" @click="loadMediums">
          <RefreshCw class="h-4 w-4" />
        </UButton>
      </form>
    </div>

    <AppErrorState v-if="error" title="Mediums unavailable" :message="error" retryable @retry="loadMediums" />
    <USkeleton v-else-if="loading" class="h-48 w-full" />
    <AppEmptyState v-else-if="!mediums.length" title="No matching mediums" description="Add a destination account or change your filters." />
    <ul v-else class="grid gap-3 lg:grid-cols-2 xl:grid-cols-3">
      <li v-for="medium in mediums" :key="medium.id" class="flex flex-col gap-3 rounded-lg border border-default bg-default p-4">
        <div>
          <div class="flex flex-wrap items-center gap-1.5">
            <h2 class="min-w-0 break-words text-sm font-semibold">{{ medium.account_name }}</h2>
            <UBadge :color="medium.is_active && !medium.is_archived ? 'success' : 'neutral'" variant="soft" size="sm">
              {{ medium.is_archived ? 'Archived' : medium.is_active ? 'Active' : 'Disabled' }}
            </UBadge>
            <UBadge v-if="medium.category === 'manual'" color="warning" variant="soft" size="sm">Manual</UBadge>
            <UBadge
              v-if="medium.platform_key === 'telegraph'"
              :color="medium.telegraph?.auto_publish_enabled ? 'primary' : medium.telegraph?.connection_status === 'connected' ? 'success' : 'neutral'"
              variant="soft"
              size="sm"
            >
              {{ medium.telegraph?.auto_publish_enabled ? 'Auto-publish' : medium.telegraph?.connection_status === 'connected' ? 'Telegraph connected' : 'Setup Telegraph' }}
            </UBadge>
          </div>
          <p class="mt-1 text-xs text-muted">{{ medium.platform_name }} · {{ mediumCategories[medium.category] }}</p>
          <a v-if="publicHttpLink(medium.profile_url)" :href="publicHttpLink(medium.profile_url)" target="_blank" rel="noopener noreferrer" class="mt-1 inline-flex items-center gap-1 text-xs text-primary">
            Open profile <ExternalLink class="h-3 w-3" />
          </a>
        </div>
        <dl class="grid grid-cols-2 gap-2 rounded-md border border-default p-2.5 text-xs">
          <div><dt class="text-muted">Backlink limit</dt><dd>{{ formatAccountPostingLimit(medium, 'backlink_post') }}</dd></div>
          <div><dt class="text-muted">Random limit</dt><dd>{{ formatAccountPostingLimit(medium, 'random_post') }}</dd></div>
          <div v-if="medium.category === 'editorial'">
            <dt class="text-muted">Article length</dt>
            <dd v-if="medium.article_min_words != null && medium.article_max_words != null">
              {{ medium.article_min_words }}–{{ medium.article_max_words }} words
            </dd>
            <dd v-else>Default</dd>
          </div>
        </dl>
        <p class="text-xs text-muted">Applies to all active websites</p>
        <p v-if="medium.ai_instructions" class="line-clamp-2 whitespace-pre-wrap text-xs text-muted">
          <span class="font-medium text-default">AI instructions:</span> {{ medium.ai_instructions }}
        </p>
        <p v-if="medium.notes" class="line-clamp-3 whitespace-pre-wrap text-xs">{{ medium.notes }}</p>
        <div v-if="medium.platform_key === 'telegraph'" class="space-y-1.5 rounded-md border border-default bg-slate-50/50 p-2.5 text-xs dark:bg-slate-900/40">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="font-medium">telegra.ph integration</span>
            <span class="text-muted">
              {{ medium.telegraph?.author_name ? `Author: ${medium.telegraph.author_name}` : (medium.telegraph?.short_name || 'No author set') }}
            </span>
          </div>
          <div class="flex flex-wrap gap-1.5">
            <UButton
              v-if="!medium.telegraph?.has_credentials"
              size="xs"
              color="primary"
              variant="soft"
              :loading="telegraphBusy"
              @click="runTelegraphAction('create-account', medium.id)"
            >
              Create Telegraph account
            </UButton>
            <UButton
              v-else
              size="xs"
              color="neutral"
              variant="outline"
              :loading="telegraphBusy"
              @click="runTelegraphAction('test', medium.id)"
            >
              Test Telegraph
            </UButton>
            <UButton
              size="xs"
              :color="medium.telegraph?.auto_publish_enabled ? 'primary' : 'neutral'"
              :variant="medium.telegraph?.auto_publish_enabled ? 'soft' : 'outline'"
              :disabled="!medium.telegraph?.has_credentials || telegraphBusy"
              @click="toggleTelegraphAutoPublish(medium)"
            >
              {{ medium.telegraph?.auto_publish_enabled ? 'Auto-publish: ON' : 'Auto-publish: OFF' }}
            </UButton>
          </div>
        </div>
        <div v-if="medium.category === 'editorial' && activeWebsites.length" class="space-y-1">
          <h3 class="text-xs font-medium">Editorial integration settings</h3>
          <div class="flex flex-wrap gap-2">
            <UButton
              v-for="site in activeWebsites"
              :key="site.id"
              :to="{ path: '/articles', query: { website_id: site.id, medium_id: medium.id } }"
              color="neutral"
              variant="outline"
              size="xs"
            >
              {{ site.name }} CMS settings
            </UButton>
          </div>
        </div>
        <div class="mt-auto flex flex-wrap gap-1.5 border-t border-default pt-3">
          <UButton color="neutral" variant="outline" size="xs" @click="openPublished(medium)">
            Published{{ (medium.published_count ?? 0) > 0 ? ` (${medium.published_count})` : '' }}
          </UButton>
          <UButton color="neutral" variant="outline" size="xs" @click="selected = medium; targetsOpen = true">Posting targets</UButton>
          <UButton v-if="medium.category === 'manual'" color="neutral" variant="outline" size="xs" @click="selected = medium; manualOpen = true">Manual tasks</UButton>
          <template v-if="!medium.is_archived">
            <UButton color="neutral" variant="ghost" size="xs" :disabled="saving" @click="openEditor(medium)">Edit</UButton>
            <UButton color="neutral" variant="ghost" size="xs" :disabled="saving" @click="toggleMedium(medium)">{{ medium.is_active ? 'Disable' : 'Enable' }}</UButton>
            <UButton color="error" variant="ghost" size="xs" :disabled="saving" @click="archiveTarget = medium; archiveOpen = true">Archive</UButton>
          </template>
        </div>
      </li>
    </ul>
    </template>

    <MediumEditor
      v-if="editorOpen"
      v-model:open="editorOpen"
      :medium="editing"
      :platforms="platforms"
      :category="category === 'all' ? 'editorial' : category"
      :saving="saving"
      :telegraph-busy="telegraphBusy"
      :error="saveError"
      @close="closeEditor"
      @save="saveMedium"
      @platform-created="handlePlatformCreated"
      @telegraph-action="runTelegraphAction"
    />
    <MediumPlatformsDialog v-model:open="platformsOpen" :platforms="platforms" @changed="loadPlatforms" />
    <MediumPostingTargetsDialog
      v-model:open="targetsOpen"
      :medium="selected"
      :websites="sites.websitesCatalog"
      @updated="updateSelected"
    />
    <UModal v-model:open="manualOpen" :title="selected ? `Manual tasks · ${selected.account_name}` : 'Manual tasks'" :ui="{ content: 'sm:max-w-3xl' }">
      <template #body><MediumManualTasks v-if="manualOpen && selected" :medium="selected" @changed="loadMediums" /></template>
    </UModal>
    <UModal
      v-model:open="publishedOpen"
      :title="selected ? `Published articles & posts · ${selected.account_name}` : 'Published articles & posts'"
      :ui="{ content: 'sm:max-w-5xl' }"
    >
      <template #body>
        <MediumPublishedList v-if="publishedOpen && selected" :medium="selected" :page-size="15" />
      </template>
    </UModal>
    <AppConfirmDialog
      v-model:open="archiveOpen"
      title="Archive medium?"
      :description="`Archive ${archiveTarget?.account_name ?? 'this medium'} and disable it for new posts.`"
      confirm-label="Archive"
      confirm-color="error"
      :loading="saving"
      @confirm="archiveMedium"
    />
  </div>
</template>
