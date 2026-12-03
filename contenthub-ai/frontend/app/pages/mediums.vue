<script setup lang="ts">
import { ExternalLink, Plus, RefreshCw } from 'lucide-vue-next'
import type { Medium, MediumCategory, MediumInput, MediumPlatform } from '~/types/mediums'
import { formatPostingLimit, mediumCategories, publicHttpLink } from '~/utils/mediums'
import { extractErrorMessage } from '~/utils/format'

const api = useMediumsApi()
const route = useRoute()
const sites = useUiStore()
const toast = useToast()
const categories = { all: 'All', ...mediumCategories } as const
const initialCategory = String(route.query.category ?? '')
const category = ref<MediumCategory | 'all'>(
  initialCategory in mediumCategories ? initialCategory as MediumCategory : 'all',
)
const search = ref('')
const appliedSearch = ref('')
const website = ref<number | null>(null)
const status = ref<'all' | 'active' | 'disabled' | 'archived'>('all')

const mediums = ref<Medium[]>([])
const platforms = ref<MediumPlatform[]>([])
const loading = ref(false)
const error = ref('')
const editorOpen = ref(false)
const platformsOpen = ref(false)
const targetsOpen = ref(false)
const manualOpen = ref(false)
const editing = ref<Medium | null>(null)
const selected = ref<Medium | null>(null)
const archiveTarget = ref<Medium | null>(null)
const archiveOpen = ref(false)
const saving = ref(false)
const saveError = ref('')
let version = 0

function websiteName(id: number) {
  return sites.websitesCatalog.find(site => site.id === id)?.name ?? `Website #${id}`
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

async function saveMedium(input: MediumInput) {
  saving.value = true
  saveError.value = ''
  try {
    await api.save(editing.value?.id ?? null, input)
    editorOpen.value = false
    await loadMediums()
    toast.add({ title: 'Medium saved', color: 'success' })
  }
  catch (err) {
    saveError.value = extractErrorMessage(err, 'Could not save this medium.')
  }
  finally {
    saving.value = false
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

watch([category, appliedSearch, website, status], () => void loadMediums())
onMounted(() => {
  void loadMediums()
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
          </div>
          <p class="mt-1 text-xs text-muted">{{ medium.platform_name }} · {{ mediumCategories[medium.category] }}</p>
          <a v-if="publicHttpLink(medium.profile_url)" :href="publicHttpLink(medium.profile_url)" target="_blank" rel="noopener noreferrer" class="mt-1 inline-flex items-center gap-1 text-xs text-primary">
            Open profile <ExternalLink class="h-3 w-3" />
          </a>
        </div>
        <dl class="grid grid-cols-2 gap-2 rounded-md border border-default p-2.5 text-xs">
          <div><dt class="text-muted">Backlink daily / monthly</dt><dd>{{ formatPostingLimit(medium.backlink_posts_per_day) }} / {{ formatPostingLimit(medium.backlink_posts_per_month) }}</dd></div>
          <div><dt class="text-muted">Random daily / monthly</dt><dd>{{ formatPostingLimit(medium.random_posts_per_day) }} / {{ formatPostingLimit(medium.random_posts_per_month) }}</dd></div>
        </dl>
        <p class="text-xs text-muted">{{ medium.assigned_website_ids.map(websiteName).join(', ') || 'No websites assigned' }}</p>
        <p v-if="medium.notes" class="line-clamp-3 whitespace-pre-wrap text-xs">{{ medium.notes }}</p>
        <div v-if="medium.category === 'editorial' && medium.assigned_website_ids.length" class="space-y-1">
          <h3 class="text-xs font-medium">Editorial integration settings</h3>
          <div class="flex flex-wrap gap-2">
            <UButton
              v-for="id in medium.assigned_website_ids"
              :key="id"
              :to="{ path: '/articles', query: { website_id: id, medium_id: medium.id } }"
              color="neutral"
              variant="outline"
              size="xs"
            >
              {{ websiteName(id) }} CMS settings
            </UButton>
          </div>
        </div>
        <div class="mt-auto flex flex-wrap gap-1.5 border-t border-default pt-3">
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

    <MediumEditor
      v-model:open="editorOpen"
      :medium="editing"
      :platforms="platforms"
      :category="category === 'all' ? 'editorial' : category"
      :websites="sites.websitesCatalog"
      :saving="saving"
      :error="saveError"
      @save="saveMedium"
    />
    <MediumPlatformsDialog v-model:open="platformsOpen" :platforms="platforms" @changed="loadPlatforms" />
    <MediumPostingTargetsDialog
      v-model:open="targetsOpen"
      :medium="selected"
      :websites="sites.websitesCatalog"
      @updated="updateSelected"
    />
    <UModal v-model:open="manualOpen" :title="selected ? `Manual tasks · ${selected.account_name}` : 'Manual tasks'" :ui="{ content: 'sm:max-w-3xl' }">
      <template #body><MediumManualTasks v-if="manualOpen && selected" :medium="selected" /></template>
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
