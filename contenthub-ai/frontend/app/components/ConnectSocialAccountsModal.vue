<script setup lang="ts">
import {
  Building2,
  ExternalLink,
  Link2,
  Search,
  Settings,
} from 'lucide-vue-next'
import type {
  SocialPublishingAccountItem,
  WebsiteConnectAccountsResult,
} from '~/types/socialIntegrations'
import { getSocialAccountStatusBadge } from '~/types/socialIntegrations'
import { extractErrorMessage } from '~/utils/format'

const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{
  websiteId: number
  websiteName: string
}>()
const emit = defineEmits<{
  saved: [result: WebsiteConnectAccountsResult]
}>()

const { request } = useApiClient()
const toast = useToast()

const loading = ref(false)
const saving = ref(false)
const errorMessage = ref<string | null>(null)
const accounts = ref<SocialPublishingAccountItem[]>([])
const selectedIds = ref<number[]>([])
const platformFilter = ref<string>('all')
const searchQuery = ref('')

const platformItems = computed(() => {
  const seen = new Map<string, string>()
  for (const acc of accounts.value) {
    if (!seen.has(acc.platform_key)) {
      seen.set(acc.platform_key, acc.platform_display_name)
    }
  }
  return [
    { label: 'All Platforms', value: 'all' },
    ...Array.from(seen.entries()).map(([value, label]) => ({ label, value })),
  ]
})

const filteredAccounts = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return accounts.value.filter((acc) => {
    if (platformFilter.value !== 'all' && acc.platform_key !== platformFilter.value) {
      return false
    }
    if (!q) return true
    const biz = acc.business_associations.map(b => (b.name || '').toLowerCase()).join(' ')
    const oauths = acc.authorizations.map(a => a.oauth_account_name.toLowerCase()).join(' ')
    return (
      acc.account_name.toLowerCase().includes(q)
      || acc.external_account_id.toLowerCase().includes(q)
      || acc.platform_display_name.toLowerCase().includes(q)
      || biz.includes(q)
      || oauths.includes(q)
    )
  })
})

function isSelected(accountId: number): boolean {
  return selectedIds.value.includes(accountId)
}

function toggleSelected(accountId: number) {
  if (isSelected(accountId)) {
    selectedIds.value = selectedIds.value.filter(id => id !== accountId)
  }
  else {
    selectedIds.value = [...selectedIds.value, accountId]
  }
}

async function loadAvailable() {
  loading.value = true
  errorMessage.value = null
  try {
    const list = await request<SocialPublishingAccountItem[]>(
      `/api/v1/websites/${props.websiteId}/social-accounts/available`,
    )
    accounts.value = list
    selectedIds.value = list
      .filter(acc => acc.is_assigned_to_current_website)
      .map(acc => acc.id)
  }
  catch (err) {
    errorMessage.value = extractErrorMessage(
      err,
      'Could not load authorized social accounts.',
    )
  }
  finally {
    loading.value = false
  }
}

async function saveConnections() {
  saving.value = true
  try {
    const result = await request<WebsiteConnectAccountsResult>(
      `/api/v1/websites/${props.websiteId}/social-accounts`,
      {
        method: 'PUT',
        body: { publishing_account_ids: selectedIds.value },
      },
    )
    const parts: string[] = []
    if (result.added_count > 0) parts.push(`${result.added_count} connected`)
    if (result.removed_count > 0) parts.push(`${result.removed_count} removed`)
    if (result.flagged_posts_count > 0) {
      parts.push(`${result.flagged_posts_count} unpublished post(s) flagged for review`)
    }
    toast.add({
      title: 'Website social connections saved',
      description: parts.length
        ? `${props.websiteName}: ${parts.join(', ')}.`
        : `Updated connections for ${props.websiteName}.`,
      color: 'success',
    })
    emit('saved', result)
    open.value = false
  }
  catch (err) {
    toast.add({
      title: 'Could not save connections',
      description: extractErrorMessage(err, 'Try again.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

watch(open, (val) => {
  if (val) {
    platformFilter.value = 'all'
    searchQuery.value = ''
    void loadAvailable()
  }
})
</script>

<template>
  <UModal
    v-model:open="open"
    :title="`Connect Accounts — ${websiteName}`"
    description="Select existing authorized social publishing accounts to connect to this website. No additional OAuth login is required."
    :ui="{ content: 'sm:max-w-3xl' }"
  >
    <template #body>
      <div class="space-y-4 text-xs">
        <div class="flex flex-wrap items-center gap-2">
          <USelect
            v-model="platformFilter"
            :items="platformItems"
            value-key="value"
            size="xs"
            class="w-44"
          />
          <div class="relative min-w-52 flex-1">
            <Search class="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
            <UInput
              v-model="searchQuery"
              size="xs"
              placeholder="Search by Page name, ID, Business Portfolio, or OAuth account…"
              class="w-full pl-7"
            />
          </div>
          <span class="text-[11px] font-medium text-slate-500">
            {{ selectedIds.length }} selected
          </span>
        </div>

        <AppErrorState
          v-if="errorMessage && !loading"
          title="Could not load social accounts"
          :message="errorMessage"
          retryable
          @retry="loadAvailable"
        />

        <div v-else-if="loading" class="space-y-2">
          <USkeleton v-for="i in 3" :key="i" class="h-16 w-full" />
        </div>

        <div
          v-else-if="accounts.length === 0"
          class="rounded-lg border border-dashed border-slate-300 p-6 text-center dark:border-slate-700"
        >
          <p class="text-sm font-medium text-slate-800 dark:text-slate-200">
            No authorized social accounts available yet
          </p>
          <p class="mt-1 text-xs text-slate-500">
            Connect your Facebook account(s) first in Settings to discover Meta Business Portfolios and Pages.
          </p>
          <UButton
            to="/settings#social-media-integrations"
            color="primary"
            size="xs"
            class="mt-3"
            @click="open = false"
          >
            <Settings class="mr-1 h-3.5 w-3.5" />
            Open Settings → Social Media Integrations
          </UButton>
        </div>

        <div
          v-else-if="filteredAccounts.length === 0"
          class="rounded-md border border-slate-200 p-6 text-center text-slate-500 dark:border-slate-800"
        >
          No accounts match your current filter.
        </div>

        <div
          v-else
          class="max-h-[52vh] divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-200 dark:divide-slate-800 dark:border-slate-800"
        >
          <label
            v-for="acc in filteredAccounts"
            :key="acc.id"
            class="flex cursor-pointer items-start gap-3 p-3 transition hover:bg-slate-50/80 dark:hover:bg-slate-800/40"
          >
            <input
              type="checkbox"
              class="mt-1 h-4 w-4 rounded border-slate-300 text-primary focus:ring-primary"
              :checked="isSelected(acc.id)"
              @change="toggleSelected(acc.id)"
            >
            <img
              v-if="acc.profile_image_url"
              :src="acc.profile_image_url"
              :alt="acc.account_name"
              class="mt-0.5 h-8 w-8 shrink-0 rounded-full border border-slate-200 object-cover dark:border-slate-700"
            >
            <div class="min-w-0 flex-1 space-y-1">
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="text-sm font-semibold text-slate-900 dark:text-slate-100">
                  {{ acc.account_name }}
                </span>
                <UBadge color="neutral" variant="subtle" size="xs">
                  {{ acc.platform_display_name }}
                </UBadge>
                <UBadge
                  :color="getSocialAccountStatusBadge(acc.status).color"
                  variant="subtle"
                  size="xs"
                >
                  {{ acc.publishing_readiness_label }}
                </UBadge>
                <UBadge v-if="!acc.is_active" color="neutral" variant="outline" size="xs">
                  Disabled globally
                </UBadge>
                <a
                  v-if="acc.profile_url"
                  :href="acc.profile_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="text-slate-400 hover:text-primary"
                  @click.stop
                >
                  <ExternalLink class="h-3 w-3" />
                </a>
              </div>

              <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500">
                <span class="font-mono">ID: {{ acc.external_account_id }}</span>
                <span v-if="acc.business_associations.length" class="inline-flex items-center gap-1">
                  <Building2 class="h-3 w-3" />
                  {{ acc.business_associations.map(b => b.name).filter(Boolean).join(', ') }}
                </span>
                <span v-if="acc.authorizations.length">
                  OAuth: {{ acc.authorizations.map(a => a.oauth_account_name).join(', ') }}
                </span>
              </div>

              <div class="flex flex-wrap items-center gap-1.5 pt-0.5">
                <span class="text-[11px] text-slate-400">
                  Medium: {{ acc.medium_name || 'Auto' }} (Backlink {{ acc.backlink_frequency_label }} · Random {{ acc.random_frequency_label }})
                </span>
              </div>

              <div v-if="acc.assigned_websites.length" class="flex flex-wrap items-center gap-1 pt-0.5">
                <span class="text-[10px] text-slate-400">Assigned websites:</span>
                <UBadge
                  v-for="site in acc.assigned_websites"
                  :key="site.website_id"
                  :color="site.website_id === websiteId ? 'primary' : 'info'"
                  variant="soft"
                  size="xs"
                >
                  <Link2 class="mr-1 h-2.5 w-2.5" />
                  {{ site.website_name }}{{ site.website_id === websiteId ? ' (Current)' : '' }}
                </UBadge>
              </div>
            </div>
          </label>
        </div>

        <p v-if="accounts.length > 0" class="text-[11px] text-slate-400">
          One Page can be connected to multiple websites. Posting limits apply once per unique Page and distribute backlink slots across its assigned websites.
        </p>
      </div>
    </template>

    <template #footer>
      <div class="flex w-full items-center justify-between gap-2">
        <UButton
          to="/settings#social-media-integrations"
          color="neutral"
          variant="link"
          size="xs"
          @click="open = false"
        >
          Manage OAuth in Settings
        </UButton>
        <div class="flex items-center gap-2">
          <UButton color="neutral" variant="outline" size="sm" @click="open = false">
            Cancel
          </UButton>
          <UButton
            color="primary"
            size="sm"
            :loading="saving"
            :disabled="loading || accounts.length === 0"
            @click="saveConnections"
          >
            Save Connections
          </UButton>
        </div>
      </div>
    </template>
  </UModal>
</template>
