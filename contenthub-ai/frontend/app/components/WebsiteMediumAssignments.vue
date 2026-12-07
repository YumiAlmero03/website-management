<script setup lang="ts">
import type { SocialProfileItem } from '~/types/api'
import type { Medium } from '~/types/mediums'
import { extractErrorMessage } from '~/utils/format'
import { formatAccountPostingLimit, formatActivePostingLimit, mediumCategories, publicHttpLink } from '~/utils/mediums'

const props = defineProps<{ websiteId: number; profiles: SocialProfileItem[] }>()
const api = useMediumsApi()
const mediums = ref<Medium[]>([])
const loading = ref(false)
const errorMessage = ref('')
const activeMediums = computed(() => mediums.value.filter(medium => medium.is_active && !medium.is_archived))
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
    if (version === loadVersion) errorMessage.value = extractErrorMessage(error, 'Could not load mediums.')
  }
  finally {
    if (version === loadVersion) loading.value = false
  }
}

watch(() => props.websiteId, () => {
  mediums.value = []
  void load()
}, { immediate: true })
</script>

<template>
  <section class="space-y-3 rounded-lg border border-default bg-default p-4">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="text-sm font-semibold">Social and Manual Mediums</h2>
        <p class="mt-1 text-xs text-muted">
          Active mediums automatically apply to all active websites and enforce shared platform rules (such as daily, weekly, or monthly limits).
        </p>
      </div>
      <UButton to="/mediums" size="xs" color="neutral" variant="outline">Manage Mediums</UButton>
    </div>
    <UAlert v-if="errorMessage" color="error" :description="errorMessage" />
    <p v-if="loading" role="status" class="text-sm text-muted">Loading active mediums…</p>
    <p v-else-if="!activeMediums.length" class="text-sm text-muted">No active Social or Manual Mediums configured yet.</p>
    <ul v-else class="divide-y divide-default">
      <li v-for="medium in activeMediums" :key="medium.id" class="flex flex-wrap justify-between gap-3 py-3">
        <div>
          <span class="text-sm font-medium">{{ medium.account_name }}</span>
          <span class="ml-2 text-xs text-muted">{{ medium.platform_name }} · {{ mediumCategories[medium.category] }}</span>
          <p class="mt-1 text-xs text-muted">
            Backlink {{ formatAccountPostingLimit(medium, 'backlink_post') }}
            · Random {{ formatAccountPostingLimit(medium, 'random_post') }}
          </p>
          <p v-for="allocation in medium.website_allocations.filter(item => item.website_id === websiteId)" :key="allocation.website_id" class="text-xs text-muted">
            Website caps · Backlink {{ formatActivePostingLimit(allocation, 'backlink_post') }}
            · Random {{ formatActivePostingLimit(allocation, 'random_post') }}
          </p>
          <p v-if="medium.notes" class="mt-1 whitespace-pre-wrap break-words text-xs">{{ medium.notes }}</p>
          <p v-for="profile in medium.social_profiles.filter(item => item.website_id === websiteId)" :key="profile.id" class="text-xs text-muted">
            Linked profile {{ profile.profile_name }}
          </p>
        </div>
        <div class="flex flex-wrap items-start gap-2">
          <UBadge color="success" variant="subtle">Active across sites</UBadge>
          <UBadge v-if="medium.category === 'manual'" color="warning" variant="subtle">Manual</UBadge>
          <a v-if="publicHttpLink(medium.profile_url)" :href="publicHttpLink(medium.profile_url)" target="_blank" rel="noopener noreferrer" class="text-xs text-primary underline">Open profile</a>
        </div>
      </li>
    </ul>
  </section>
</template>
