<script setup lang="ts">
import type { SocialProfileItem } from '~/types/api'
import type { Medium } from '~/types/mediums'
import { extractErrorMessage } from '~/utils/format'
import { formatPostingLimit, mediumCategories, publicHttpLink } from '~/utils/mediums'

const props = defineProps<{ websiteId: number; profiles: SocialProfileItem[] }>()
const emit = defineEmits<{ changed: [] }>()
const api = useMediumsApi()
const toast = useToast()
const mediums = ref<Medium[]>([])
const selectedMediumId = ref(0)
const profileId = ref(0)
const loading = ref(false)
const saving = ref(false)
const errorMessage = ref('')
const assigned = computed(() => mediums.value.filter(medium => medium.assigned_website_ids.includes(props.websiteId)))
const selectedMedium = computed(() => mediums.value.find(medium => medium.id === selectedMediumId.value))
const availableProfiles = computed(() => props.profiles.filter(profile => profile.platform_key === selectedMedium.value?.platform_key))
let loadVersion = 0

async function load() {
  const version = ++loadVersion
  loading.value = true
  errorMessage.value = ''
  try {
    const [social, manual] = await Promise.all([api.list({ category: 'social' }), api.list({ category: 'manual' })])
    if (version === loadVersion) mediums.value = [...social.items, ...manual.items]
  }
  catch (error) {
    if (version === loadVersion) errorMessage.value = extractErrorMessage(error, 'Could not load medium assignments.')
  }
  finally {
    if (version === loadVersion) loading.value = false
  }
}

async function assign() {
  const mediumId = selectedMediumId.value
  const websiteId = props.websiteId
  if (!mediumId || saving.value) return
  saving.value = true
  errorMessage.value = ''
  try {
    const updated = await api.attachSocialProfile(mediumId, websiteId, profileId.value || null)
    if (websiteId !== props.websiteId) return
    mediums.value = mediums.value.map(medium => medium.id === updated.id ? updated : medium)
    selectedMediumId.value = 0
    toast.add({ title: 'Website medium assignment saved', color: 'success' })
    emit('changed')
  }
  catch (error) {
    if (websiteId === props.websiteId) errorMessage.value = extractErrorMessage(error, 'Could not assign this medium.')
  }
  finally {
    saving.value = false
  }
}

watch(() => props.websiteId, () => {
  mediums.value = []
  selectedMediumId.value = 0
  void load()
}, { immediate: true })
watch(selectedMediumId, () => { profileId.value = 0 })
</script>

<template>
  <section class="space-y-3 rounded-lg border border-default bg-default p-4">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="text-sm font-semibold">Social and Manual Mediums</h2>
        <p class="mt-1 text-xs text-muted">Assign a shared account to this website. Link an existing profile to keep its connection and publishing preferences.</p>
      </div>
      <UButton to="/mediums" size="xs" color="neutral" variant="outline">Manage Mediums</UButton>
    </div>
    <UAlert v-if="errorMessage" color="error" :description="errorMessage" />
    <p v-if="loading" role="status" class="text-sm text-muted">Loading assigned mediums…</p>
    <p v-else-if="!assigned.length" class="text-sm text-muted">This website has no assigned Social or Manual Mediums.</p>
    <ul v-else class="divide-y divide-default">
      <li v-for="medium in assigned" :key="medium.id" class="flex flex-wrap justify-between gap-3 py-3">
        <div>
          <span class="text-sm font-medium">{{ medium.account_name }}</span>
          <span class="ml-2 text-xs text-muted">{{ medium.platform_name }} · {{ mediumCategories[medium.category] }}</span>
          <p class="mt-1 text-xs text-muted">
            Backlink daily / monthly {{ formatPostingLimit(medium.backlink_posts_per_day) }} / {{ formatPostingLimit(medium.backlink_posts_per_month) }}
            · Random daily / monthly {{ formatPostingLimit(medium.random_posts_per_day) }} / {{ formatPostingLimit(medium.random_posts_per_month) }}
          </p>
          <p v-for="allocation in medium.website_allocations.filter(item => item.website_id === websiteId)" :key="allocation.website_id" class="text-xs text-muted">
            Website caps · Backlink {{ formatPostingLimit(allocation.backlink_posts_per_day) }} / {{ formatPostingLimit(allocation.backlink_posts_per_month) }}
            · Random {{ formatPostingLimit(allocation.random_posts_per_day) }} / {{ formatPostingLimit(allocation.random_posts_per_month) }}
          </p>
          <p v-if="medium.notes" class="mt-1 whitespace-pre-wrap break-words text-xs">{{ medium.notes }}</p>
          <p v-for="profile in medium.social_profiles.filter(item => item.website_id === websiteId)" :key="profile.id" class="text-xs text-muted">
            Linked profile {{ profile.profile_name }}
          </p>
        </div>
        <div class="flex flex-wrap items-start gap-2">
          <UBadge color="success" variant="subtle">Assigned</UBadge>
          <UBadge v-if="medium.category === 'manual'" color="warning" variant="subtle">Manual</UBadge>
          <UBadge v-if="!medium.is_active" color="neutral" variant="subtle">Inactive</UBadge>
          <a v-if="publicHttpLink(medium.profile_url)" :href="publicHttpLink(medium.profile_url)" target="_blank" rel="noopener noreferrer" class="text-xs text-primary underline">Open profile</a>
        </div>
      </li>
    </ul>
    <form v-if="mediums.some(medium => medium.is_active)" class="flex flex-wrap items-end gap-2" @submit.prevent="assign">
      <label class="space-y-1 text-sm">
        <span>Registry account</span>
        <USelect v-model="selectedMediumId" class="block" :items="[
          { value: 0, label: 'Choose a medium' },
          ...mediums.filter(medium => medium.is_active).map(medium => ({ value: medium.id, label: `${medium.account_name} · ${medium.platform_name}${medium.assigned_website_ids.includes(websiteId) ? ' (assigned)' : ''}` })),
        ]" />
      </label>
      <label v-if="selectedMedium && availableProfiles.length" class="space-y-1 text-sm">
        <span>Existing profile (optional)</span>
        <USelect v-model="profileId" class="block" :items="[
          { value: 0, label: 'Assignment only' },
          ...availableProfiles.map(profile => ({ value: profile.id, label: profile.profile_name })),
        ]" />
      </label>
      <UButton type="submit" size="sm" :disabled="!selectedMediumId" :loading="saving">
        {{ profileId ? 'Link existing profile' : 'Assign medium' }}
      </UButton>
    </form>
  </section>
</template>
