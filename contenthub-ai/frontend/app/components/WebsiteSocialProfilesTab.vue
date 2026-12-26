<script setup lang="ts">
import {
  Building2,
  ExternalLink,
  Eye,
  Link2,
  Pencil,
  Plug,
  Plus,
  Settings,
  Share2,
  Trash2,
  Unplug,
} from 'lucide-vue-next'
import type {
  PlatformItem,
  SocialProfileItem,
} from '~/types/api'
import type { Medium } from '~/types/mediums'
import type {
  WebsiteSocialAccountAssignmentItem,
} from '~/types/socialIntegrations'
import { getSocialAccountStatusBadge } from '~/types/socialIntegrations'
import {
  getConnectionStatusMeta,
  getEligibilityStatusMeta,
  PUBLISHING_TZ_OPTIONS,
  WEEKDAY_OPTIONS,
} from '~/utils/ai'
import { extractErrorMessage, formatDateTime } from '~/utils/format'
import { formatAccountPostingLimit, publicHttpLink } from '~/utils/mediums'

const props = defineProps<{
  websiteId: number
  websiteName: string
  defaultLanguage: string
  defaultTone: string | null
  defaultCta: string | null
  defaultHashtags: string[]
}>()

const { request } = useApiClient()
const mediumsApi = useMediumsApi()
const toast = useToast()

const platforms = ref<PlatformItem[]>([])
const profiles = ref<SocialProfileItem[]>([])
const assignments = ref<WebsiteSocialAccountAssignmentItem[]>([])
const manualMediums = ref<Medium[]>([])
const loading = ref(true)
const errorMessage = ref<string | null>(null)

// Connect Accounts modal
const connectModalOpen = ref(false)

// View Account modal
const viewingAssignment = ref<WebsiteSocialAccountAssignmentItem | null>(null)

// Edit Website-Specific Instructions modal
const editingAssignment = ref<WebsiteSocialAccountAssignmentItem | null>(null)
const assignmentForm = ref({
  website_instructions: '',
  is_active: true,
})
const savingAssignment = ref(false)

// Remove Connection confirmation
const removingAssignment = ref<WebsiteSocialAccountAssignmentItem | null>(null)
const removing = ref(false)

// Add Backlink modal for Manual Mediums
const addBacklinkOpen = ref(false)
const addBacklinkMedium = ref<{ id: number; account_name: string } | null>(null)

// Manual Social Profile create/edit modal (preserved for non-OAuth / Manual profiles)
const modalOpen = ref(false)
const saving = ref(false)
const editingProfile = ref<SocialProfileItem | null>(null)
const deleteTarget = ref<SocialProfileItem | null>(null)
const deleting = ref(false)

const form = ref({
  platform_key: 'custom_social',
  profile_name: '',
  profile_url: '',
  external_account_id: '',
  publishing_method: 'manual' as 'manual' | 'api',
  is_active: true,
  generation_enabled: true,
  automatic_generation_enabled: false,
  publishing_enabled: true,
  display_timezone: 'Asia/Manila',
  preferred_publishing_days: ['mon', 'wed', 'fri'] as string[],
  preferred_publishing_times_text: '09:00, 18:00',
  daily_publishing_limit_text: '10',
  min_interval_minutes_text: '30',
  require_approval_before_publish: true,
  default_media_required: false,
  custom_language: '',
  writing_tone: '',
  platform_ai_instructions: '',
  default_hashtags_text: '',
  default_cta: '',
  preferred_length: 'medium',
  character_limit_text: '',
  include_source_url: true,
  include_hashtags: true,
  include_emojis: true,
  content_restrictions: '',
})

const linkedProfileIds = computed(() =>
  new Set(
    assignments.value
      .map(a => a.social_profile_id)
      .filter((id): id is number => typeof id === 'number'),
  ),
)

// Keep legacy/manual profiles separate from centralized connected accounts to prevent duplicates.
const manualAndLegacyProfiles = computed(() =>
  profiles.value.filter(
    p => !linkedProfileIds.value.has(p.id) && (p.publishing_method === 'manual' || p.is_active),
  ),
)

const manualPlatformOptions = computed(() =>
  platforms.value.filter(p => p.platform_key !== 'facebook'),
)

const selectedPlatform = computed<PlatformItem | null>(() =>
  platforms.value.find(p => p.platform_key === form.value.platform_key) || null,
)

function parseList(raw: string): string[] {
  return raw
    .split(',')
    .map(s => s.trim())
    .filter(Boolean)
}

function toggleWeekday(day: string) {
  if (form.value.preferred_publishing_days.includes(day)) {
    form.value.preferred_publishing_days = form.value.preferred_publishing_days.filter(d => d !== day)
  }
  else {
    form.value.preferred_publishing_days = [...form.value.preferred_publishing_days, day]
  }
}

async function loadData() {
  loading.value = true
  errorMessage.value = null
  try {
    const [plats, profs, assigns, manualRes] = await Promise.all([
      request<PlatformItem[]>('/api/v1/platforms'),
      request<SocialProfileItem[]>(`/api/v1/websites/${props.websiteId}/social-profiles`),
      request<WebsiteSocialAccountAssignmentItem[]>(
        `/api/v1/websites/${props.websiteId}/social-accounts`,
      ),
      mediumsApi.list({ category: 'manual' }),
    ])
    platforms.value = plats
    profiles.value = profs
    assignments.value = assigns
    manualMediums.value = manualRes.items.filter(m => m.is_active && !m.is_archived)
  }
  catch (err) {
    errorMessage.value = extractErrorMessage(err, 'Failed to load website social profiles.')
  }
  finally {
    loading.value = false
  }
}

function openEditInstructions(assign: WebsiteSocialAccountAssignmentItem) {
  editingAssignment.value = assign
  assignmentForm.value = {
    website_instructions: assign.website_instructions || '',
    is_active: assign.is_active,
  }
}

async function saveAssignmentInstructions() {
  if (!editingAssignment.value) return
  savingAssignment.value = true
  try {
    await request<WebsiteSocialAccountAssignmentItem>(
      `/api/v1/websites/${props.websiteId}/social-accounts/${editingAssignment.value.id}`,
      {
        method: 'PATCH',
        body: {
          website_instructions: assignmentForm.value.website_instructions.trim() || '',
          is_active: assignmentForm.value.is_active,
        },
      },
    )
    toast.add({ title: 'Website-specific instructions saved', color: 'success' })
    editingAssignment.value = null
    await loadData()
  }
  catch (err) {
    toast.add({
      title: 'Could not save instructions',
      description: extractErrorMessage(err, 'Try again.'),
      color: 'error',
    })
  }
  finally {
    savingAssignment.value = false
  }
}

async function confirmRemoveConnection() {
  if (!removingAssignment.value) return
  removing.value = true
  try {
    const res = await request<{ removed: boolean; flagged_posts_count: number; message: string }>(
      `/api/v1/websites/${props.websiteId}/social-accounts/${removingAssignment.value.id}`,
      { method: 'DELETE' },
    )
    toast.add({
      title: 'Connection removed from this website',
      description: res.message,
      color: 'neutral',
    })
    removingAssignment.value = null
    await loadData()
  }
  catch (err) {
    toast.add({
      title: 'Could not remove connection',
      description: extractErrorMessage(err, 'Try again.'),
      color: 'error',
    })
  }
  finally {
    removing.value = false
  }
}

function openAddBacklink(medium: Medium) {
  addBacklinkMedium.value = { id: medium.id, account_name: medium.account_name }
  addBacklinkOpen.value = true
}

function openCreateManualModal() {
  editingProfile.value = null
  const firstPlat = manualPlatformOptions.value[0]?.platform_key || 'custom_social'
  form.value = {
    platform_key: firstPlat,
    profile_name: `${props.websiteName} `,
    profile_url: '',
    external_account_id: '',
    publishing_method: 'manual',
    is_active: true,
    generation_enabled: true,
    automatic_generation_enabled: false,
    publishing_enabled: true,
    display_timezone: 'Asia/Manila',
    preferred_publishing_days: ['mon', 'wed', 'fri'],
    preferred_publishing_times_text: '09:00, 18:00',
    daily_publishing_limit_text: '10',
    min_interval_minutes_text: '30',
    require_approval_before_publish: true,
    default_media_required: false,
    custom_language: '',
    writing_tone: props.defaultTone || '',
    platform_ai_instructions: '',
    default_hashtags_text: (props.defaultHashtags || []).join(', '),
    default_cta: props.defaultCta || '',
    preferred_length: 'medium',
    character_limit_text: '',
    include_source_url: true,
    include_hashtags: true,
    include_emojis: true,
    content_restrictions: '',
  }
  modalOpen.value = true
}

function openEditManualModal(profile: SocialProfileItem) {
  editingProfile.value = profile
  form.value = {
    platform_key: profile.platform_key,
    profile_name: profile.profile_name,
    profile_url: profile.profile_url || '',
    external_account_id: profile.external_account_id || '',
    publishing_method: profile.publishing_method === 'api' ? 'api' : 'manual',
    is_active: profile.is_active,
    generation_enabled: profile.generation_enabled,
    automatic_generation_enabled: profile.automatic_generation_enabled,
    publishing_enabled: profile.publishing_enabled,
    display_timezone: profile.display_timezone || profile.effective_timezone || 'Asia/Manila',
    preferred_publishing_days: [...(profile.preferred_publishing_days || [])],
    preferred_publishing_times_text: (profile.preferred_publishing_times || []).join(', '),
    daily_publishing_limit_text:
      profile.daily_publishing_limit !== null ? String(profile.daily_publishing_limit) : '',
    min_interval_minutes_text:
      profile.min_interval_minutes !== null ? String(profile.min_interval_minutes) : '',
    require_approval_before_publish: profile.require_approval_before_publish,
    default_media_required: profile.default_media_required,
    custom_language: profile.custom_language || '',
    writing_tone: profile.writing_tone || '',
    platform_ai_instructions: profile.platform_ai_instructions || '',
    default_hashtags_text: profile.default_hashtags.join(', '),
    default_cta: profile.default_cta || '',
    preferred_length: profile.preferred_length || 'medium',
    character_limit_text:
      profile.character_limit !== null ? String(profile.character_limit) : '',
    include_source_url: profile.include_source_url,
    include_hashtags: profile.include_hashtags,
    include_emojis: profile.include_emojis,
    content_restrictions: profile.content_restrictions || '',
  }
  modalOpen.value = true
}

async function saveProfile() {
  if (!form.value.profile_name.trim()) return
  saving.value = true
  try {
    const parsedCharLimit = form.value.character_limit_text.trim()
      ? Number.parseInt(form.value.character_limit_text.trim(), 10)
      : null
    const parsedDailyLimit = form.value.daily_publishing_limit_text.trim()
      ? Number.parseInt(form.value.daily_publishing_limit_text.trim(), 10)
      : null
    const parsedMinInterval = form.value.min_interval_minutes_text.trim()
      ? Number.parseInt(form.value.min_interval_minutes_text.trim(), 10)
      : null

    const body: Record<string, unknown> = {
      profile_name: form.value.profile_name.trim(),
      profile_url: form.value.profile_url.trim() || null,
      external_account_id: form.value.external_account_id.trim() || null,
      publishing_method: 'manual',
      is_active: form.value.is_active,
      generation_enabled: form.value.generation_enabled,
      automatic_generation_enabled: form.value.automatic_generation_enabled,
      publishing_enabled: form.value.publishing_enabled,
      display_timezone: form.value.display_timezone || 'Asia/Manila',
      preferred_publishing_days: form.value.preferred_publishing_days,
      preferred_publishing_times: parseList(form.value.preferred_publishing_times_text),
      daily_publishing_limit: parsedDailyLimit,
      clear_daily_publishing_limit: Boolean(editingProfile.value) && parsedDailyLimit === null,
      min_interval_minutes: parsedMinInterval,
      clear_min_interval_minutes: Boolean(editingProfile.value) && parsedMinInterval === null,
      require_approval_before_publish: form.value.require_approval_before_publish,
      default_media_required: form.value.default_media_required,
      custom_language: form.value.custom_language.trim() || null,
      clear_custom_language: Boolean(editingProfile.value) && !form.value.custom_language.trim(),
      writing_tone: form.value.writing_tone.trim() || null,
      platform_ai_instructions: form.value.platform_ai_instructions.trim() || null,
      default_hashtags: parseList(form.value.default_hashtags_text),
      default_cta: form.value.default_cta.trim() || null,
      preferred_length: form.value.preferred_length || 'medium',
      character_limit: parsedCharLimit,
      clear_character_limit: Boolean(editingProfile.value) && parsedCharLimit === null,
      include_source_url: form.value.include_source_url,
      include_hashtags: form.value.include_hashtags,
      include_emojis: form.value.include_emojis,
      content_restrictions: form.value.content_restrictions.trim() || null,
    }

    if (editingProfile.value) {
      await request<SocialProfileItem>(`/api/v1/social-profiles/${editingProfile.value.id}`, {
        method: 'PATCH',
        body,
      })
      toast.add({ title: 'Manual social profile updated', color: 'success' })
    }
    else {
      body.platform_key = form.value.platform_key
      await request<SocialProfileItem>(
        `/api/v1/websites/${props.websiteId}/social-profiles`,
        { method: 'POST', body },
      )
      toast.add({ title: 'Manual social profile added', color: 'success' })
    }
    modalOpen.value = false
    await loadData()
  }
  catch (err) {
    toast.add({
      title: 'Could not save social profile',
      description: extractErrorMessage(err, 'Verify fields and timezone.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

async function confirmDeleteManual() {
  if (!deleteTarget.value) return
  deleting.value = true
  try {
    await request(`/api/v1/social-profiles/${deleteTarget.value.id}`, { method: 'DELETE' })
    profiles.value = profiles.value.filter(p => p.id !== deleteTarget.value?.id)
    toast.add({ title: 'Manual profile removed (publication history preserved)', color: 'neutral' })
    deleteTarget.value = null
  }
  catch (err) {
    toast.add({
      title: 'Delete failed',
      description: extractErrorMessage(err, 'Profile could not be removed.'),
      color: 'error',
    })
  }
  finally {
    deleting.value = false
  }
}

watch(() => props.websiteId, () => void loadData())
onMounted(() => void loadData())
</script>

<template>
  <div class="space-y-5">
    <!-- Top Header & Mandatory Connect Accounts Button -->
    <div class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-4 py-3.5 dark:border-slate-800 dark:bg-slate-900">
      <div>
        <h2 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
          Social Profiles — {{ websiteName }}
        </h2>
        <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
          Connect existing authorized social accounts from the centralized registry to this website. Manage Facebook OAuth accounts centrally in
          <NuxtLink to="/settings#social-media-integrations" class="text-primary underline">
            Settings → Social Media Integrations
          </NuxtLink>.
        </p>
      </div>
      <div class="flex flex-wrap gap-2">
        <UButton color="primary" size="xs" @click="connectModalOpen = true">
          <Plug class="mr-1 h-3.5 w-3.5" />
          Connect Accounts
        </UButton>
        <UButton color="neutral" variant="outline" size="xs" @click="openCreateManualModal">
          <Plus class="mr-1 h-3.5 w-3.5" />
          Add Manual Profile
        </UButton>
      </div>
    </div>

    <AppErrorState
      v-if="errorMessage && !loading"
      title="Social profiles unavailable"
      :message="errorMessage"
      retryable
      @retry="loadData()"
    />

    <div v-else-if="loading" class="space-y-3">
      <USkeleton class="h-36 w-full" />
      <USkeleton class="h-28 w-full" />
    </div>

    <template v-else>
      <!-- Connected Centralized Social Accounts Table (Current Website Only) -->
      <section class="rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3 dark:border-slate-800">
          <div>
            <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Connected Social Accounts ({{ assignments.length }})
            </h3>
            <p class="text-[11px] text-slate-500">
              Showing only accounts assigned to {{ websiteName }}. Posting limits are governed per unique account by its assigned Medium.
            </p>
          </div>
          <UButton to="/mediums" color="neutral" variant="ghost" size="xs">
            Manage Mediums
          </UButton>
        </div>

        <AppEmptyState
          v-if="assignments.length === 0"
          title="No social accounts connected to this website yet"
          description="Click 'Connect Accounts' to attach authorized Facebook Pages or other connected social accounts to this website."
        >
          <template #actions>
            <UButton color="primary" size="xs" @click="connectModalOpen = true">
              <Plug class="mr-1 h-3.5 w-3.5" />
              Connect Accounts
            </UButton>
            <UButton to="/settings#social-media-integrations" color="neutral" variant="outline" size="xs">
              <Settings class="mr-1 h-3.5 w-3.5" />
              Settings → Social Media Integrations
            </UButton>
          </template>
        </AppEmptyState>

        <div v-else class="overflow-x-auto">
          <table class="min-w-full divide-y divide-slate-200 text-left text-xs dark:divide-slate-800">
            <thead class="bg-slate-50 text-slate-500 dark:bg-slate-950/60 dark:text-slate-400">
              <tr>
                <th class="px-4 py-2.5 font-medium">Platform</th>
                <th class="px-3 py-2.5 font-medium">Page / Account Name</th>
                <th class="px-3 py-2.5 font-medium">Business Portfolio</th>
                <th class="px-3 py-2.5 font-medium">Assigned Medium</th>
                <th class="px-3 py-2.5 font-medium">Backlink Frequency</th>
                <th class="px-3 py-2.5 font-medium">Random Frequency</th>
                <th class="px-3 py-2.5 font-medium">Connection Status</th>
                <th class="px-3 py-2.5 font-medium">Publishing Readiness</th>
                <th class="px-4 py-2.5 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100 dark:divide-slate-800/80">
              <tr
                v-for="row in assignments"
                :key="row.id"
                class="hover:bg-slate-50/70 dark:hover:bg-slate-800/40"
              >
                <td class="px-4 py-3 font-medium text-slate-900 dark:text-slate-100">
                  <UBadge color="neutral" variant="subtle" size="xs">
                    {{ row.platform_display_name }}
                  </UBadge>
                </td>
                <td class="px-3 py-3">
                  <div class="flex items-center gap-2">
                    <img
                      v-if="row.profile_image_url"
                      :src="row.profile_image_url"
                      :alt="row.account_name"
                      class="h-6 w-6 shrink-0 rounded-full border border-slate-200 object-cover dark:border-slate-700"
                    >
                    <div class="min-w-0">
                      <div class="flex items-center gap-1">
                        <span class="font-medium text-slate-900 dark:text-slate-100">{{ row.account_name }}</span>
                        <a
                          v-if="row.profile_url"
                          :href="row.profile_url"
                          target="_blank"
                          rel="noopener noreferrer"
                          class="text-slate-400 hover:text-primary"
                        >
                          <ExternalLink class="h-3 w-3" />
                        </a>
                      </div>
                      <p class="font-mono text-[10px] text-slate-400">{{ row.external_account_id }}</p>
                      <p v-if="row.website_instructions" class="mt-0.5 line-clamp-1 max-w-xs text-[10px] text-slate-500">
                        Instructions: {{ row.website_instructions }}
                      </p>
                    </div>
                  </div>
                </td>
                <td class="px-3 py-3 text-slate-600 dark:text-slate-300">
                  <span v-if="row.business_portfolios.length">{{ row.business_portfolios.join(', ') }}</span>
                  <span v-else class="text-slate-400">Direct</span>
                </td>
                <td class="px-3 py-3 text-slate-700 dark:text-slate-300">
                  {{ row.medium_name || 'Auto' }}
                </td>
                <td class="px-3 py-3 font-mono text-[11px] text-slate-700 dark:text-slate-300">
                  {{ row.backlink_frequency_label }}
                </td>
                <td class="px-3 py-3 font-mono text-[11px] text-slate-700 dark:text-slate-300">
                  {{ row.random_frequency_label }}
                </td>
                <td class="px-3 py-3">
                  <UBadge
                    :color="getSocialAccountStatusBadge(row.connection_status).color"
                    variant="subtle"
                    size="xs"
                  >
                    {{ getSocialAccountStatusBadge(row.connection_status).label }}
                  </UBadge>
                </td>
                <td class="px-3 py-3">
                  <UBadge
                    :color="row.publishing_permitted ? 'success' : 'warning'"
                    variant="soft"
                    size="xs"
                  >
                    {{ row.publishing_permitted ? 'Ready to publish' : row.publishing_readiness_label }}
                  </UBadge>
                </td>
                <td class="px-4 py-3 text-right">
                  <div class="flex items-center justify-end gap-1">
                    <UButton
                      size="xs"
                      color="neutral"
                      variant="ghost"
                      title="View Account"
                      @click="viewingAssignment = row"
                    >
                      <Eye class="h-3.5 w-3.5" />
                      <span class="hidden xl:inline">View Account</span>
                    </UButton>
                    <UButton
                      size="xs"
                      color="neutral"
                      variant="outline"
                      title="Edit Website-Specific Instructions"
                      @click="openEditInstructions(row)"
                    >
                      <Pencil class="h-3 w-3" />
                      <span class="hidden xl:inline">Instructions</span>
                    </UButton>
                    <UButton
                      size="xs"
                      color="error"
                      variant="ghost"
                      title="Remove Connection"
                      @click="removingAssignment = row"
                    >
                      <Unplug class="h-3.5 w-3.5" />
                      <span class="hidden xl:inline">Remove</span>
                    </UButton>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- Manual Mediums & Add Backlink (Preserved without OAuth) -->
      <section
        v-if="manualMediums.length > 0"
        class="rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900"
      >
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Manual Mediums (No OAuth Required)
            </h3>
            <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              Record manual backlink placements directly for {{ websiteName }}. One manual platform placement per website is enforced automatically.
            </p>
          </div>
          <UButton to="/mediums" size="xs" color="neutral" variant="outline">
            Manage Mediums
          </UButton>
        </div>
        <ul class="mt-3 divide-y divide-slate-100 dark:divide-slate-800">
          <li
            v-for="medium in manualMediums"
            :key="medium.id"
            class="flex flex-wrap items-center justify-between gap-3 py-2.5 text-xs"
          >
            <div>
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="font-medium text-slate-900 dark:text-slate-100">{{ medium.account_name }}</span>
                <UBadge color="warning" variant="subtle" size="xs">Manual · {{ medium.platform_name }}</UBadge>
                <a
                  v-if="publicHttpLink(medium.profile_url)"
                  :href="publicHttpLink(medium.profile_url)!"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="text-primary underline"
                >
                  Open profile
                </a>
              </div>
              <p class="mt-0.5 text-[11px] text-slate-500">
                Backlink {{ formatAccountPostingLimit(medium, 'backlink_post') }}
                · Random {{ formatAccountPostingLimit(medium, 'random_post') }}
              </p>
            </div>
            <UButton
              color="primary"
              variant="soft"
              size="xs"
              @click="openAddBacklink(medium)"
            >
              <Plus class="mr-1 h-3.5 w-3.5" />
              Add Backlink
            </UButton>
          </li>
        </ul>
      </section>

      <!-- Manual / Non-Centralized Social Profiles (Preserved) -->
      <section
        v-if="manualAndLegacyProfiles.length > 0"
        class="space-y-3"
      >
        <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
          Manual &amp; Website-Specific Profiles ({{ manualAndLegacyProfiles.length }})
        </h3>
        <div class="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <div
            v-for="prof in manualAndLegacyProfiles"
            :key="prof.id"
            class="flex flex-col justify-between rounded-lg border border-slate-200 bg-white p-4 text-xs dark:border-slate-800 dark:bg-slate-900"
          >
            <div class="space-y-2">
              <div class="flex items-start justify-between gap-2">
                <div class="flex flex-wrap items-center gap-1.5">
                  <Share2 class="h-3.5 w-3.5 text-teal-600" />
                  <span class="font-semibold text-slate-900 dark:text-slate-100">{{ prof.profile_name }}</span>
                  <UBadge color="neutral" variant="subtle" size="xs">{{ prof.platform_display_name }}</UBadge>
                  <UBadge :color="getConnectionStatusMeta(prof.connection_status).color" variant="subtle" size="xs">
                    {{ getConnectionStatusMeta(prof.connection_status).label }}
                  </UBadge>
                  <UBadge :color="getEligibilityStatusMeta(prof.publishing_eligibility_status).color" variant="soft" size="xs">
                    {{ getEligibilityStatusMeta(prof.publishing_eligibility_status).label }}
                  </UBadge>
                </div>
                <div class="flex shrink-0 items-center gap-1">
                  <UButton color="neutral" variant="outline" size="xs" @click="openEditManualModal(prof)">
                    <Pencil class="h-3 w-3" />
                  </UButton>
                  <UButton color="error" variant="ghost" size="xs" @click="deleteTarget = prof">
                    <Trash2 class="h-3 w-3" />
                  </UButton>
                </div>
              </div>
              <p v-if="prof.profile_url" class="truncate font-mono text-[11px] text-slate-500">
                {{ prof.profile_url }}
              </p>
              <div class="flex flex-wrap gap-1.5">
                <SocialProfileTestPost :profile="prof" />
              </div>
            </div>
            <div class="mt-3 flex items-center justify-between border-t border-slate-100 pt-2 text-[11px] text-slate-400 dark:border-slate-800">
              <span>Method: {{ prof.publishing_method === 'api' ? 'Legacy API' : 'Manual Publish' }}</span>
              <span>Last pub: {{ prof.last_published_at ? formatDateTime(prof.last_published_at, prof.effective_timezone) : 'Never' }}</span>
            </div>
          </div>
        </div>
      </section>
    </template>

    <!-- Connect Accounts Modal (Centralized Registry) -->
    <ConnectSocialAccountsModal
      v-model:open="connectModalOpen"
      :website-id="websiteId"
      :website-name="websiteName"
      @saved="loadData()"
    />

    <!-- View Account Details Modal -->
    <UModal
      :open="Boolean(viewingAssignment)"
      :title="viewingAssignment ? `${viewingAssignment.account_name} (${viewingAssignment.platform_display_name})` : 'Account Details'"
      :ui="{ content: 'sm:max-w-xl' }"
      @update:open="(val) => { if (!val) viewingAssignment = null }"
    >
      <template #body>
        <div v-if="viewingAssignment" class="space-y-4 text-xs">
          <div class="flex items-center gap-3">
            <img
              v-if="viewingAssignment.profile_image_url"
              :src="viewingAssignment.profile_image_url"
              :alt="viewingAssignment.account_name"
              class="h-11 w-11 rounded-full border border-slate-200 object-cover dark:border-slate-700"
            >
            <div>
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="text-sm font-semibold text-slate-900 dark:text-slate-100">
                  {{ viewingAssignment.account_name }}
                </span>
                <UBadge :color="getSocialAccountStatusBadge(viewingAssignment.connection_status).color" variant="subtle" size="xs">
                  {{ viewingAssignment.publishing_readiness_label }}
                </UBadge>
              </div>
              <p class="font-mono text-[11px] text-slate-500">
                External ID: {{ viewingAssignment.external_account_id }}
              </p>
              <a
                v-if="viewingAssignment.profile_url"
                :href="viewingAssignment.profile_url"
                target="_blank"
                rel="noopener noreferrer"
                class="inline-flex items-center gap-1 text-primary underline"
              >
                {{ viewingAssignment.profile_url }}
                <ExternalLink class="h-3 w-3" />
              </a>
            </div>
          </div>

          <dl class="grid grid-cols-2 gap-3 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
            <div>
              <dt class="text-slate-400">Business Portfolios</dt>
              <dd class="mt-0.5 font-medium">
                {{ viewingAssignment.business_portfolios.length ? viewingAssignment.business_portfolios.join(', ') : 'Direct / Personal' }}
              </dd>
            </div>
            <div>
              <dt class="text-slate-400">Assigned Medium</dt>
              <dd class="mt-0.5 font-medium">
                {{ viewingAssignment.medium_name || 'Auto' }}
              </dd>
            </div>
            <div>
              <dt class="text-slate-400">Backlink Frequency</dt>
              <dd class="mt-0.5 font-mono">{{ viewingAssignment.backlink_frequency_label }}</dd>
            </div>
            <div>
              <dt class="text-slate-400">Random Frequency</dt>
              <dd class="mt-0.5 font-mono">{{ viewingAssignment.random_frequency_label }}</dd>
            </div>
          </dl>

          <div class="space-y-1.5">
            <h4 class="font-semibold text-slate-800 dark:text-slate-200">
              Authorized OAuth Connections ({{ viewingAssignment.authorizations.length }})
            </h4>
            <ul class="divide-y divide-slate-100 rounded-md border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
              <li
                v-for="auth in viewingAssignment.authorizations"
                :key="auth.id"
                class="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
              >
                <div>
                  <span class="font-medium">{{ auth.oauth_account_name }}</span>
                  <span v-if="auth.business_name" class="ml-1.5 inline-flex items-center gap-1 text-slate-500">
                    <Building2 class="h-3 w-3" /> {{ auth.business_name }}
                  </span>
                </div>
                <UBadge :color="getSocialAccountStatusBadge(auth.status).color" variant="subtle" size="xs">
                  {{ auth.publishing_permitted ? 'Publishing permitted' : auth.status }}
                </UBadge>
              </li>
            </ul>
          </div>

          <div class="space-y-1.5">
            <h4 class="font-semibold text-slate-800 dark:text-slate-200">
              Connected Websites ({{ viewingAssignment.assigned_websites.length }})
            </h4>
            <div class="flex flex-wrap gap-1.5">
              <UBadge
                v-for="site in viewingAssignment.assigned_websites"
                :key="site.website_id"
                :color="site.website_id === websiteId ? 'primary' : 'info'"
                variant="soft"
                size="xs"
              >
                <Link2 class="mr-1 h-2.5 w-2.5" />
                {{ site.website_name }}
              </UBadge>
            </div>
          </div>

          <div v-if="viewingAssignment.website_instructions" class="space-y-1">
            <h4 class="font-semibold text-slate-800 dark:text-slate-200">
              Website-Specific Instructions ({{ websiteName }})
            </h4>
            <p class="whitespace-pre-wrap rounded-md bg-slate-50 p-2.5 text-slate-700 dark:bg-slate-950/60 dark:text-slate-300">
              {{ viewingAssignment.website_instructions }}
            </p>
          </div>
        </div>
      </template>
      <template #footer>
        <div class="flex w-full justify-end gap-2">
          <UButton to="/settings#social-media-integrations" color="neutral" variant="link" size="xs" @click="viewingAssignment = null">
            Manage in Settings
          </UButton>
          <UButton color="neutral" variant="outline" size="xs" @click="viewingAssignment = null">
            Close
          </UButton>
        </div>
      </template>
    </UModal>

    <!-- Edit Website-Specific Instructions Modal -->
    <UModal
      :open="Boolean(editingAssignment)"
      :title="editingAssignment ? `Edit Instructions — ${editingAssignment.account_name}` : 'Edit Instructions'"
      @update:open="(val) => { if (!val) editingAssignment = null }"
    >
      <template #body>
        <form class="space-y-4 text-xs" @submit.prevent="saveAssignmentInstructions">
          <p class="text-slate-500">
            These instructions apply only when generating posts for <strong>{{ websiteName }}</strong> on <strong>{{ editingAssignment?.account_name }}</strong>.
          </p>
          <div>
            <label class="mb-1 block font-medium text-slate-700 dark:text-slate-300">
              Website-Specific AI Instructions
            </label>
            <UTextarea
              v-model="assignmentForm.website_instructions"
              :rows="4"
              placeholder="Optional tone, CTA, angle, or hashtag preferences specific to this website on this Page…"
              class="w-full"
            />
          </div>
          <label class="flex cursor-pointer items-center gap-2">
            <USwitch v-model="assignmentForm.is_active" size="xs" />
            <span>Connection active for {{ websiteName }}</span>
          </label>
          <div class="flex justify-end gap-2 pt-2">
            <UButton type="button" color="neutral" variant="outline" size="sm" @click="editingAssignment = null">
              Cancel
            </UButton>
            <UButton type="submit" color="primary" size="sm" :loading="savingAssignment">
              Save Instructions
            </UButton>
          </div>
        </form>
      </template>
    </UModal>

    <!-- Remove Connection Confirmation -->
    <AppConfirmDialog
      :open="Boolean(removingAssignment)"
      title="Remove social account connection?"
      :description="removingAssignment ? `Remove '${removingAssignment.account_name}' from '${websiteName}'? This only removes this website's assignment — it will NOT revoke OAuth authorization, delete the account, disconnect other websites, or delete publication history. Any unpublished posts for this assignment will be flagged for review.` : ''"
      confirm-label="Remove Connection"
      confirm-color="error"
      :loading="removing"
      @confirm="confirmRemoveConnection"
      @update:open="(val) => { if (!val) removingAssignment = null }"
    />

    <!-- Add Backlink Modal for Manual Mediums -->
    <AddBacklinkModal
      v-model:open="addBacklinkOpen"
      :default-website-id="websiteId"
      :fallback-website="{ id: websiteId, name: websiteName }"
      :medium="addBacklinkMedium"
      @saved="toast.add({ title: 'Backlink saved', color: 'success' })"
    />

    <!-- Add / Edit Manual Social Profile Modal (No Facebook OAuth forms here) -->
    <UModal
      v-model:open="modalOpen"
      :title="editingProfile ? `Edit ${editingProfile.profile_name}` : 'Add Manual Social Profile'"
    >
      <template #body>
        <form class="max-h-[75vh] space-y-4 overflow-y-auto pr-1 text-xs" @submit.prevent="saveProfile">
          <p class="rounded-md bg-slate-50 p-2.5 text-[11px] text-slate-600 dark:bg-slate-950/60 dark:text-slate-300">
            For Facebook API publishing, authorize your account in <strong>Settings → Social Media Integrations</strong> and use <strong>Connect Accounts</strong> instead.
          </p>
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label class="mb-1 block font-medium">Platform *</label>
              <select
                v-model="form.platform_key"
                :disabled="Boolean(editingProfile)"
                class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs disabled:opacity-60 dark:border-slate-700 dark:bg-slate-900"
              >
                <option v-for="plat in manualPlatformOptions" :key="plat.id" :value="plat.platform_key">
                  {{ plat.display_name }}
                </option>
              </select>
            </div>
            <div>
              <label class="mb-1 block font-medium">Profile Name *</label>
              <UInput v-model="form.profile_name" size="sm" required />
            </div>
            <div>
              <label class="mb-1 block font-medium">Profile URL</label>
              <UInput v-model="form.profile_url" size="sm" placeholder="https://..." />
            </div>
            <div>
              <label class="mb-1 block font-medium">Display Timezone</label>
              <select
                v-model="form.display_timezone"
                class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 text-xs dark:border-slate-700 dark:bg-slate-900"
              >
                <option v-for="tz in PUBLISHING_TZ_OPTIONS" :key="tz.value" :value="tz.value">
                  {{ tz.label }}
                </option>
              </select>
            </div>
          </div>

          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label class="mb-1 block font-medium">Daily Publishing Limit</label>
              <UInput v-model="form.daily_publishing_limit_text" type="number" size="sm" placeholder="e.g. 10" />
            </div>
            <div>
              <label class="mb-1 block font-medium">Minimum Interval (min)</label>
              <UInput v-model="form.min_interval_minutes_text" type="number" size="sm" placeholder="e.g. 30" />
            </div>
          </div>

          <div>
            <label class="mb-1 block font-medium">Preferred Publishing Days</label>
            <div class="flex flex-wrap gap-1.5">
              <button
                v-for="d in WEEKDAY_OPTIONS"
                :key="d.value"
                type="button"
                :class="[
                  'rounded border px-2 py-1 text-[11px] font-medium transition-colors',
                  form.preferred_publishing_days.includes(d.value)
                    ? 'border-teal-600 bg-teal-50 text-teal-800 dark:bg-teal-950/60 dark:text-teal-200'
                    : 'border-slate-200 text-slate-500 dark:border-slate-700',
                ]"
                @click="toggleWeekday(d.value)"
              >
                {{ d.label }}
              </button>
            </div>
          </div>

          <div>
            <label class="mb-1 block font-medium">Platform AI Instructions</label>
            <UTextarea v-model="form.platform_ai_instructions" :rows="2" size="sm" />
          </div>

          <div class="flex justify-end gap-2 pt-2">
            <UButton type="button" color="neutral" variant="outline" size="sm" @click="modalOpen = false">
              Cancel
            </UButton>
            <UButton type="submit" color="primary" size="sm" :loading="saving">
              {{ editingProfile ? 'Save Profile' : 'Create Manual Profile' }}
            </UButton>
          </div>
        </form>
      </template>
    </UModal>

    <AppConfirmDialog
      :open="Boolean(deleteTarget)"
      title="Delete Manual Profile?"
      :description="deleteTarget ? `Delete '${deleteTarget.profile_name}'? Existing publication history snapshots remain preserved.` : ''"
      confirm-label="Delete Profile"
      confirm-color="error"
      :loading="deleting"
      @confirm="confirmDeleteManual"
      @update:open="(val) => { if (!val) deleteTarget = null }"
    />
  </div>
</template>
