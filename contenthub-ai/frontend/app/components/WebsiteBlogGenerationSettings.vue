<script setup lang="ts">
import {
  Check,
  Pencil,
  Plus,
  RotateCcw,
  Save,
  Sparkles,
  Trash2,
  X,
} from 'lucide-vue-next'
import type {
  BlogCategory,
  BlogGenerationSettings,
  BlogPublishingProfile,
} from '~/types/blogGeneration'
import { formatDiscoverySignals, partitionBlogCategories } from '~/utils/blogGeneration'
import { extractErrorMessage } from '~/utils/format'

const props = defineProps<{ websiteId: number; domain: string }>()
const api = useBlogGenerationApi()
const toast = useToast()

const form = ref<BlogGenerationSettings | null>(null)
const profiles = ref<BlogPublishingProfile[]>([])
const categories = ref<BlogCategory[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')

// Blog Categories state
const categoryError = ref('')
const addingCategory = ref(false)
const discovering = ref(false)
const busyCategoryIds = reactive(new Set<number>())
const newCategoryName = ref('')
const newCategoryDescription = ref('')
const editingId = ref<number | null>(null)
const editName = ref('')
const editDescription = ref('')
const deleteTarget = ref<BlogCategory | null>(null)
const deleting = ref(false)

const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const frequencies = [
  { label: 'Daily', value: 'daily' },
  { label: 'Weekly', value: 'weekly' },
  { label: 'Monthly', value: 'monthly' },
]

const partitioned = computed(() => partitionBlogCategories(categories.value))
const activeApprovedCount = computed(
  () => partitioned.value.approved.filter(cat => cat.is_enabled).length,
)

const profileId = computed({
  get: () => form.value?.publishing_profile_id ?? 0,
  set: (value: number) => {
    if (form.value) form.value.publishing_profile_id = value || null
  },
})

const profileOptions = computed(() => {
  const ownDomain = props.domain.trim().toLowerCase().replace(/^www\.|\.$/g, '')
  function isSameSite(value: string) {
    const domain = new URL(value).hostname.toLowerCase().replace(/^www\.|\.$/g, '')
    return domain === ownDomain || domain.endsWith(`.${ownDomain}`)
  }
  const available = profiles.value.filter(profile => {
    if (profile.medium_id || !profile.enabled || profile.connection_status !== 'connected'
      || !profile.last_verified_at || !['wordpress', 'wordpress_com', 'blogger'].includes(profile.platform)
      || !profile.destination_url) return false
    try {
      return isSameSite(profile.destination_url)
        && (profile.platform !== 'wordpress' || isSameSite(profile.api_url || profile.destination_url))
    }
    catch {
      return false
    }
  }).map(profile => ({ label: profile.name, value: profile.id }))
  const current = form.value?.publishing_profile_id
  if (current && !available.some(profile => profile.value === current)) {
    available.push({ label: 'Previously selected integration needs verification', value: current })
  }
  return [{ label: 'Manual posting', value: 0 }, ...available]
})

function localTimes(settings: BlogGenerationSettings): BlogGenerationSettings {
  return {
    ...settings,
    generation_time: settings.generation_time.slice(0, 5),
    publication_time: settings.publication_time.slice(0, 5),
  }
}

async function load() {
  const siteId = props.websiteId
  error.value = ''
  categoryError.value = ''
  loading.value = true
  try {
    const [settings, integrations, cats] = await Promise.all([
      api.getSettings(siteId),
      api.getPublishingProfiles(siteId),
      api.listCategories(siteId),
    ])
    if (siteId === props.websiteId) {
      form.value = localTimes(settings)
      profiles.value = integrations
      categories.value = cats
    }
  }
  catch (failure) {
    if (siteId === props.websiteId) error.value = extractErrorMessage(failure, 'Could not load blog settings.')
  }
  finally {
    if (siteId === props.websiteId) loading.value = false
  }
}

async function save() {
  if (!form.value || saving.value) return
  const siteId = props.websiteId
  const { timezone: _timezone, ...data } = form.value
  error.value = ''
  saving.value = true
  try {
    const saved = await api.saveSettings(siteId, { ...data, posts: Number(data.posts) })
    if (siteId === props.websiteId) form.value = localTimes(saved)
    toast.add({ title: 'Blog generation settings saved', color: 'success' })
  }
  catch (failure) {
    error.value = extractErrorMessage(failure, 'Could not save blog settings.')
  }
  finally {
    saving.value = false
  }
}

function replaceCategory(updated: BlogCategory) {
  const index = categories.value.findIndex(item => item.id === updated.id)
  if (index >= 0) categories.value.splice(index, 1, updated)
  else categories.value.push(updated)
}

async function addCategory() {
  const name = newCategoryName.value.trim()
  if (!name || addingCategory.value) return
  const siteId = props.websiteId
  categoryError.value = ''
  addingCategory.value = true
  try {
    const created = await api.createCategory(siteId, {
      name,
      description: newCategoryDescription.value.trim() || null,
      is_enabled: true,
    })
    if (siteId === props.websiteId) {
      replaceCategory(created)
      newCategoryName.value = ''
      newCategoryDescription.value = ''
      toast.add({ title: `Added category "${created.name}"`, color: 'success' })
    }
  }
  catch (failure) {
    categoryError.value = extractErrorMessage(failure, 'Could not add blog category.')
  }
  finally {
    addingCategory.value = false
  }
}

function startEdit(category: BlogCategory) {
  editingId.value = category.id
  editName.value = category.name
  editDescription.value = category.description || ''
  categoryError.value = ''
}

function cancelEdit() {
  editingId.value = null
  editName.value = ''
  editDescription.value = ''
}

async function saveEdit(category: BlogCategory) {
  const name = editName.value.trim()
  if (!name || busyCategoryIds.has(category.id)) return
  const siteId = props.websiteId
  categoryError.value = ''
  busyCategoryIds.add(category.id)
  try {
    const updated = await api.updateCategory(siteId, category.id, {
      name,
      description: editDescription.value.trim(),
    })
    if (siteId === props.websiteId) {
      replaceCategory(updated)
      cancelEdit()
      toast.add({ title: `Updated category "${updated.name}"`, color: 'success' })
    }
  }
  catch (failure) {
    categoryError.value = extractErrorMessage(failure, 'Could not update category.')
  }
  finally {
    busyCategoryIds.delete(category.id)
  }
}

async function toggleEnabled(category: BlogCategory, enabled: boolean) {
  if (busyCategoryIds.has(category.id)) return
  const siteId = props.websiteId
  categoryError.value = ''
  busyCategoryIds.add(category.id)
  try {
    const updated = await api.updateCategory(siteId, category.id, { is_enabled: enabled })
    if (siteId === props.websiteId) replaceCategory(updated)
  }
  catch (failure) {
    categoryError.value = extractErrorMessage(failure, 'Could not update category status.')
  }
  finally {
    busyCategoryIds.delete(category.id)
  }
}

async function reviewSuggestion(category: BlogCategory, approvalStatus: 'approved' | 'rejected') {
  if (busyCategoryIds.has(category.id)) return
  const siteId = props.websiteId
  categoryError.value = ''
  busyCategoryIds.add(category.id)
  try {
    const updated = await api.updateCategory(siteId, category.id, {
      approval_status: approvalStatus,
      is_enabled: approvalStatus === 'approved',
    })
    if (siteId === props.websiteId) {
      replaceCategory(updated)
      toast.add({
        title: approvalStatus === 'approved'
          ? `Approved category "${updated.name}"`
          : `Rejected category "${updated.name}"`,
        color: approvalStatus === 'approved' ? 'success' : 'neutral',
      })
    }
  }
  catch (failure) {
    categoryError.value = extractErrorMessage(failure, 'Could not review suggested category.')
  }
  finally {
    busyCategoryIds.delete(category.id)
  }
}

async function confirmDeleteCategory() {
  const target = deleteTarget.value
  if (!target || deleting.value) return
  const siteId = props.websiteId
  deleting.value = true
  categoryError.value = ''
  try {
    await api.deleteCategory(siteId, target.id)
    if (siteId === props.websiteId) {
      categories.value = categories.value.filter(item => item.id !== target.id)
      if (editingId.value === target.id) cancelEdit()
      toast.add({ title: `Removed category "${target.name}"`, color: 'neutral' })
    }
    deleteTarget.value = null
  }
  catch (failure) {
    categoryError.value = extractErrorMessage(failure, 'Could not remove category.')
  }
  finally {
    deleting.value = false
  }
}

async function discoverFromScan() {
  if (discovering.value) return
  const siteId = props.websiteId
  categoryError.value = ''
  discovering.value = true
  try {
    const result = await api.discoverCategories(siteId)
    if (siteId === props.websiteId) {
      categories.value = result.categories
      toast.add({
        title: result.discovered_count
          ? `Discovered ${result.discovered_count} suggested ${result.discovered_count === 1 ? 'category' : 'categories'}`
          : 'No new categories found from scanned content',
        description: result.used_localai
          ? 'Classified and normalized via LocalAI.'
          : 'Extracted via Python scanner signals (LocalAI unavailable or skipped).',
        color: result.discovered_count ? 'info' : 'neutral',
      })
    }
  }
  catch (failure) {
    categoryError.value = extractErrorMessage(failure, 'Could not discover categories from website scan.')
  }
  finally {
    discovering.value = false
  }
}

watch(() => props.websiteId, () => {
  cancelEdit()
  deleteTarget.value = null
  void load()
}, { immediate: true })
</script>

<template>
  <section id="website-blog-generation" class="scroll-mt-20 space-y-6 rounded-lg border border-default bg-default p-5">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="text-base font-semibold">Blog Generation</h2>
      <NuxtLink
        :to="{ path: '/website-blogs', query: { website_id: websiteId, publishing_profiles: '1' } }"
        class="text-sm text-primary hover:underline"
      >Manage publishing profiles in Website Blogs</NuxtLink>
    </div>
    <UAlert v-if="error" color="error" :description="error" />
    <p v-if="loading" class="text-sm text-muted" role="status">Loading blog settings…</p>
    <UButton v-else-if="!form" color="neutral" variant="outline" @click="load">Reload settings</UButton>
    <form v-else class="space-y-4" @submit.prevent="save">
      <div class="grid gap-4 sm:grid-cols-3">
        <UFormField label="Number of blog posts">
          <UInput v-model.number="form.posts" type="number" min="1" max="30" step="1" required class="w-full" />
        </UFormField>
        <UFormField label="Frequency">
          <USelect v-model="form.frequency" :items="frequencies" class="w-full" />
        </UFormField>
        <UFormField label="Preferred publication time (Asia/Manila)">
          <UInput v-model="form.publication_time" type="time" required class="w-full" />
        </UFormField>
        <UFormField label="Automatic weekly generation">
          <USwitch v-model="form.automatic_generation_enabled" />
        </UFormField>
        <UFormField label="Weekly generation day">
          <USelect
            v-model="form.generation_day"
            :items="weekdays.map((label, value) => ({ label, value }))"
            class="w-full"
          />
        </UFormField>
        <UFormField label="Weekly generation time (Asia/Manila)">
          <UInput v-model="form.generation_time" type="time" required class="w-full" />
        </UFormField>
        <UFormField label="Publishing integration" class="sm:col-span-2">
          <USelect v-model="profileId" :items="profileOptions" class="w-full" />
        </UFormField>
        <UFormField label="Article language">
          <UInput v-model="form.article_language" maxlength="64" required class="w-full" />
        </UFormField>
      </div>
      <UFormField label="Additional writing instructions">
        <UTextarea v-model="form.writing_instructions" maxlength="4000" :rows="3" class="w-full" />
      </UFormField>
      <p class="text-sm text-muted">Every draft requires approval before publication.</p>
      <UButton type="submit" :loading="saving"><Save class="size-4" /> Save blog settings</UButton>
    </form>

    <!-- Website-Specific Blog Categories -->
    <div v-if="!loading && form" class="space-y-4 border-t border-default pt-5">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-semibold">Blog Categories</h3>
            <UBadge variant="soft" :color="activeApprovedCount ? 'success' : 'warning'">
              {{ activeApprovedCount }} active
            </UBadge>
            <UBadge v-if="partitioned.suggested.length" variant="soft" color="info">
              {{ partitioned.suggested.length }} suggested from scan
            </UBadge>
          </div>
          <p class="mt-1 text-xs text-muted">
            Website-specific categories used for random topic distribution and LocalAI keyword research.
            Existing website keywords are never reused as primary keywords.
          </p>
        </div>
        <UButton
          color="neutral"
          variant="outline"
          size="sm"
          :loading="discovering"
          @click="discoverFromScan"
        >
          <Sparkles class="size-4" /> Discover from Website Scan
        </UButton>
      </div>

      <UAlert v-if="categoryError" color="error" :description="categoryError" />

      <form class="grid gap-2 sm:grid-cols-12" @submit.prevent="addCategory">
        <div class="sm:col-span-5">
          <UInput
            v-model="newCategoryName"
            placeholder="Add category (e.g., Casino, Slots, Sports, Game Guides)"
            maxlength="150"
            class="w-full"
          />
        </div>
        <div class="sm:col-span-5">
          <UInput
            v-model="newCategoryDescription"
            placeholder="Optional scope or guidance for LocalAI research"
            maxlength="500"
            class="w-full"
          />
        </div>
        <div class="sm:col-span-2">
          <UButton
            type="submit"
            class="w-full justify-center"
            :disabled="!newCategoryName.trim()"
            :loading="addingCategory"
          >
            <Plus class="size-4" /> Add
          </UButton>
        </div>
      </form>

      <!-- Suggested categories pending admin approval -->
      <div
        v-if="partitioned.suggested.length"
        class="space-y-2 rounded-lg border border-info/30 bg-info/5 p-3"
      >
        <div class="flex items-center justify-between">
          <p class="text-xs font-semibold text-info">
            Suggested Categories from Website Scan (pending approval)
          </p>
        </div>
        <ul class="divide-y divide-default">
          <li
            v-for="cat in partitioned.suggested"
            :key="cat.id"
            class="flex flex-wrap items-center justify-between gap-2 py-2 first:pt-0 last:pb-0"
          >
            <div class="min-w-0 flex-1 space-y-1">
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="text-sm font-medium">{{ cat.name }}</span>
                <UBadge variant="soft" color="info" size="xs">Website Scan</UBadge>
                <UBadge
                  v-for="sig in formatDiscoverySignals(cat.evidence_json)"
                  :key="sig"
                  variant="outline"
                  color="neutral"
                  size="xs"
                >
                  {{ sig }}
                </UBadge>
              </div>
              <p v-if="cat.description" class="text-xs text-muted">{{ cat.description }}</p>
            </div>
            <div class="flex items-center gap-1.5">
              <UButton
                size="xs"
                color="success"
                variant="soft"
                :loading="busyCategoryIds.has(cat.id)"
                @click="reviewSuggestion(cat, 'approved')"
              >
                <Check class="size-3.5" /> Approve
              </UButton>
              <UButton
                size="xs"
                color="error"
                variant="ghost"
                :loading="busyCategoryIds.has(cat.id)"
                @click="reviewSuggestion(cat, 'rejected')"
              >
                <X class="size-3.5" /> Reject
              </UButton>
            </div>
          </li>
        </ul>
      </div>

      <!-- Approved / Configured Categories -->
      <div v-if="partitioned.approved.length" class="divide-y divide-default rounded-lg border border-default">
        <div
          v-for="cat in partitioned.approved"
          :key="cat.id"
          class="flex flex-wrap items-center justify-between gap-3 px-3 py-2.5"
        >
          <template v-if="editingId === cat.id">
            <div class="grid flex-1 gap-2 sm:grid-cols-2">
              <UInput v-model="editName" maxlength="150" placeholder="Category name" class="w-full" />
              <UInput v-model="editDescription" maxlength="500" placeholder="Optional description" class="w-full" />
            </div>
            <div class="flex items-center gap-1.5">
              <UButton
                size="xs"
                :disabled="!editName.trim()"
                :loading="busyCategoryIds.has(cat.id)"
                @click="saveEdit(cat)"
              >
                <Check class="size-3.5" /> Save
              </UButton>
              <UButton size="xs" color="neutral" variant="ghost" @click="cancelEdit">
                Cancel
              </UButton>
            </div>
          </template>
          <template v-else>
            <div class="min-w-0 flex-1 space-y-0.5">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-sm font-medium" :class="{ 'text-muted line-through': !cat.is_enabled }">
                  {{ cat.name }}
                </span>
                <UBadge variant="soft" :color="cat.source === 'manual' ? 'neutral' : 'info'" size="xs">
                  {{ cat.source === 'manual' ? 'Manual' : 'Website Scan' }}
                </UBadge>
                <UBadge v-if="!cat.is_enabled" variant="soft" color="warning" size="xs">
                  Disabled
                </UBadge>
              </div>
              <p v-if="cat.description" class="text-xs text-muted">{{ cat.description }}</p>
            </div>
            <div class="flex items-center gap-2">
              <USwitch
                :model-value="cat.is_enabled"
                :disabled="busyCategoryIds.has(cat.id)"
                :aria-label="`Enable ${cat.name}`"
                @update:model-value="value => toggleEnabled(cat, Boolean(value))"
              />
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                square
                :aria-label="`Edit ${cat.name}`"
                @click="startEdit(cat)"
              >
                <Pencil class="size-3.5" />
              </UButton>
              <UButton
                size="xs"
                color="error"
                variant="ghost"
                square
                :aria-label="`Remove ${cat.name}`"
                @click="deleteTarget = cat"
              >
                <Trash2 class="size-3.5" />
              </UButton>
            </div>
          </template>
        </div>
      </div>
      <p v-else class="rounded-lg border border-dashed border-default p-4 text-center text-xs text-muted">
        No approved blog categories yet. Add categories above or run Website Scan discovery to populate suggestions.
      </p>

      <!-- Rejected categories (kept to prevent scan reintroduction) -->
      <details v-if="partitioned.rejected.length" class="rounded-lg border border-default px-3 py-2 text-xs">
        <summary class="cursor-pointer font-medium text-muted">
          Rejected scan categories ({{ partitioned.rejected.length }}) — excluded from future scans
        </summary>
        <ul class="mt-2 divide-y divide-default">
          <li
            v-for="cat in partitioned.rejected"
            :key="cat.id"
            class="flex items-center justify-between gap-2 py-1.5"
          >
            <span class="text-muted">{{ cat.name }}</span>
            <div class="flex items-center gap-1">
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :loading="busyCategoryIds.has(cat.id)"
                @click="reviewSuggestion(cat, 'approved')"
              >
                <RotateCcw class="size-3" /> Restore
              </UButton>
              <UButton
                size="xs"
                color="error"
                variant="ghost"
                square
                :aria-label="`Delete ${cat.name}`"
                @click="deleteTarget = cat"
              >
                <Trash2 class="size-3" />
              </UButton>
            </div>
          </li>
        </ul>
      </details>
    </div>

    <AppConfirmDialog
      :open="Boolean(deleteTarget)"
      title="Remove blog category?"
      :description="deleteTarget ? `Remove &quot;${deleteTarget.name}&quot; from this website's Blog Categories? Existing planned articles keep their recorded category name.` : ''"
      confirm-label="Remove category"
      confirm-color="error"
      :loading="deleting"
      @update:open="open => { if (!open) deleteTarget = null }"
      @confirm="confirmDeleteCategory"
    />
  </section>
</template>
