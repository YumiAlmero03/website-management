<script setup lang="ts">
import { ExternalLink, Link2, Plus, RefreshCw } from 'lucide-vue-next'
import type { BacklinkBankListResponse, BacklinkIndexingItem, PaginationMeta } from '~/types/api'
import { backlinkStatusColor } from '~/utils/backlinkIndexing'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

const props = defineProps<{
  websiteId: number
  websiteName: string
  highlightBacklinkId?: number | null
}>()

const { request } = useApiClient()
const toast = useToast()

const loading = ref(true)
const errorMessage = ref('')
const items = ref<BacklinkIndexingItem[]>([])
const meta = ref<PaginationMeta>({ page: 1, page_size: 20, total_items: 0, total_pages: 0 })
const tierFilter = ref('')

const createModalOpen = ref(false)
const saving = ref(false)
const form = ref({
  referring_url: '',
  destination_url: '',
  anchor_text: '',
  backlink_tier: 'tier_1' as 'tier_1' | 'tier_2' | 'tier_3',
  parent_backlink_id: '' as string,
  platform_key: 'custom',
})

async function loadBacklinkBank(page = 1) {
  loading.value = true
  errorMessage.value = ''
  try {
    const res = await request<BacklinkBankListResponse>(
      `/api/v1/websites/${props.websiteId}/backlink-bank`,
      {
        query: {
          page,
          page_size: 20,
          backlink_tier: tierFilter.value || undefined,
        },
      },
    )
    items.value = res.items
    meta.value = res.meta
  }
  catch (err) {
    errorMessage.value = extractErrorMessage(err, 'Could not load Website Backlink Bank.')
  }
  finally {
    loading.value = false
  }
}

function openCreateModal() {
  form.value = {
    referring_url: '',
    destination_url: '',
    anchor_text: '',
    backlink_tier: 'tier_1',
    parent_backlink_id: '',
    platform_key: 'custom',
  }
  createModalOpen.value = true
}

async function saveManualBacklink() {
  saving.value = true
  try {
    await request(`/api/v1/websites/${props.websiteId}/backlink-bank`, {
      method: 'POST',
      body: {
        referring_url: form.value.referring_url.trim(),
        destination_url: form.value.destination_url.trim() || null,
        anchor_text: form.value.anchor_text.trim() || null,
        backlink_tier: form.value.backlink_tier,
        parent_backlink_id: form.value.parent_backlink_id
          ? Number(form.value.parent_backlink_id)
          : null,
        platform_key: form.value.platform_key.trim() || 'custom',
      },
    })
    createModalOpen.value = false
    toast.add({ title: 'Backlink record saved', color: 'success' })
    await loadBacklinkBank(1)
  }
  catch (err) {
    toast.add({
      title: 'Could not save backlink record',
      description: extractErrorMessage(err, 'Verify URL and parent backlink details.'),
      color: 'error',
    })
  }
  finally {
    saving.value = false
  }
}

const statusBadgeColor = backlinkStatusColor

watch([() => props.websiteId, tierFilter], () => {
  void loadBacklinkBank(1)
})

onMounted(() => {
  void loadBacklinkBank(1)
})
</script>

<template>
  <section class="rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
    <div class="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-4 py-3 dark:border-slate-800">
      <div>
        <h2 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
          Backlink Bank — {{ websiteName }}
        </h2>
        <p class="mt-0.5 text-xs text-slate-500">
          Published referring URLs, Tier 1/2/3 relationships, and synchronized indexing &amp; verification states.
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <select
          v-model="tierFilter"
          class="h-8 rounded-md border border-slate-200 bg-white px-2.5 text-xs dark:border-slate-700 dark:bg-slate-950"
        >
          <option value="">All Tiers</option>
          <option value="tier_1">Tier 1</option>
          <option value="tier_2">Tier 2</option>
          <option value="tier_3">Tier 3</option>
        </select>
        <UButton size="xs" color="neutral" variant="outline" :loading="loading" @click="loadBacklinkBank(meta.page)">
          <RefreshCw class="mr-1 h-3.5 w-3.5" />
          Sync &amp; Refresh
        </UButton>
        <NuxtLink to="/backlink-indexing">
          <UButton size="xs" color="neutral" variant="outline">
            <Link2 class="mr-1 h-3.5 w-3.5" />
            Open Backlink Indexing
          </UButton>
        </NuxtLink>
        <UButton size="xs" color="primary" @click="openCreateModal">
          <Plus class="mr-1 h-3.5 w-3.5" />
          Add Tier Backlink
        </UButton>
      </div>
    </div>

    <div v-if="loading && !items.length" class="p-4">
      <USkeleton class="h-40 w-full" />
    </div>

    <AppErrorState
      v-else-if="errorMessage"
      class="m-4"
      title="Could not load Backlink Bank"
      :message="errorMessage"
      retryable
      @retry="loadBacklinkBank(meta.page)"
    />

    <AppEmptyState
      v-else-if="!items.length"
      title="No backlinks recorded yet"
      description="Published editorial articles, social posts, manual medium links, or Tier 1/2/3 entries will appear here automatically."
      icon="Link2"
    />

    <div v-else class="overflow-x-auto">
      <table class="min-w-full divide-y divide-slate-200 text-left text-xs dark:divide-slate-800">
        <thead class="bg-slate-50 text-slate-500 dark:bg-slate-950/60 dark:text-slate-400">
          <tr>
            <th class="px-4 py-2.5 font-medium">ID / Tier</th>
            <th class="px-4 py-2.5 font-medium">Referring Page</th>
            <th class="px-4 py-2.5 font-medium">Destination &amp; Anchor</th>
            <th class="px-4 py-2.5 font-medium">Medium / Platform</th>
            <th class="px-4 py-2.5 font-medium">Backlink Verification</th>
            <th class="px-4 py-2.5 font-medium">Google Index</th>
            <th class="px-4 py-2.5 font-medium">IndexNow</th>
            <th class="px-4 py-2.5 font-medium">Last Checked</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100 dark:divide-slate-800/80">
          <tr
            v-for="item in items"
            :key="item.id"
            :class="[
              'hover:bg-slate-50/70 dark:hover:bg-slate-800/40',
              highlightBacklinkId === item.id ? 'bg-teal-50/70 dark:bg-teal-950/30' : '',
            ]"
          >
            <td class="px-4 py-2.5 align-top">
              <div class="font-mono text-[11px] font-semibold">#{{ item.id }}</div>
              <UBadge color="neutral" variant="soft" size="xs" class="mt-0.5">
                {{ item.backlink_tier.replace('_', ' ').toUpperCase() }}
              </UBadge>
              <p v-if="item.parent_backlink_id" class="mt-0.5 text-[10px] text-slate-500">
                Parent #{{ item.parent_backlink_id }}
              </p>
            </td>
            <td class="max-w-xs px-4 py-2.5 align-top">
              <a
                :href="item.referring_url"
                target="_blank"
                rel="noopener noreferrer"
                class="inline-flex items-center gap-1 break-all font-medium text-teal-700 hover:underline dark:text-teal-300"
              >
                <span>{{ item.referring_url }}</span>
                <ExternalLink class="h-3 w-3 shrink-0" />
              </a>
              <p class="mt-0.5 text-[11px] text-slate-500">
                Published {{ formatDateTime(item.published_at) }}
              </p>
            </td>
            <td class="max-w-xs px-4 py-2.5 align-top">
              <p class="break-all text-slate-700 dark:text-slate-200">
                {{ item.destination_url || '—' }}
              </p>
              <p v-if="item.anchor_text" class="mt-0.5 text-[11px] text-slate-500">
                Anchor: {{ item.anchor_text }}
              </p>
            </td>
            <td class="px-4 py-2.5 align-top">
              <p class="font-medium text-slate-800 dark:text-slate-200">
                {{ item.medium_account_name || 'Direct / External' }}
              </p>
              <p class="text-[11px] text-slate-500">{{ item.platform_key }}</p>
            </td>
            <td class="px-4 py-2.5 align-top">
              <UBadge :color="statusBadgeColor(item.backlink_verification_status)" variant="subtle" size="xs">
                {{ item.backlink_verification_status.replaceAll('_', ' ') }}
              </UBadge>
              <p v-if="item.http_status" class="mt-0.5 text-[11px] text-slate-500">
                HTTP {{ item.http_status }}
              </p>
            </td>
            <td class="px-4 py-2.5 align-top">
              <UBadge :color="statusBadgeColor(item.google_index_status)" variant="subtle" size="xs">
                {{ item.google_index_status.replaceAll('_', ' ') }}
              </UBadge>
              <p v-if="item.gsc_coverage_state" class="mt-0.5 text-[10px] text-slate-500">
                {{ item.gsc_coverage_state }}
              </p>
            </td>
            <td class="px-4 py-2.5 align-top">
              <UBadge :color="statusBadgeColor(item.indexnow_status)" variant="subtle" size="xs">
                {{ item.indexnow_status.replaceAll('_', ' ') }}
              </UBadge>
            </td>
            <td class="px-4 py-2.5 align-top text-[11px] text-slate-500">
              <p>{{ formatDateTime(item.last_checked_at) }}</p>
              <p v-if="item.next_scheduled_check_at" class="mt-0.5 text-[10px]">
                Next: {{ formatDateTime(item.next_scheduled_check_at) }}
              </p>
            </td>
          </tr>
        </tbody>
      </table>

      <div v-if="meta.total_pages > 1" class="flex items-center justify-between border-t border-slate-200 px-4 py-3 dark:border-slate-800">
        <span class="text-xs text-slate-500">
          Page {{ meta.page }} of {{ meta.total_pages }} ({{ meta.total_items }} backlinks)
        </span>
        <UPagination
          :page="meta.page"
          :total="meta.total_items"
          :items-per-page="meta.page_size"
          size="sm"
          @update:page="loadBacklinkBank"
        />
      </div>
    </div>

    <UModal v-model:open="createModalOpen" title="Add Backlink Bank Record">
      <template #body>
        <form class="space-y-3 text-xs" @submit.prevent="saveManualBacklink">
          <div>
            <label class="mb-1 block font-medium">Referring Published URL *</label>
            <UInput v-model="form.referring_url" placeholder="https://partner-blog.example.com/article" required class="w-full" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Destination Target URL</label>
            <UInput v-model="form.destination_url" placeholder="https://target-site.com/guide" class="w-full" />
          </div>
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="mb-1 block font-medium">Backlink Tier</label>
              <select
                v-model="form.backlink_tier"
                class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
              >
                <option value="tier_1">Tier 1</option>
                <option value="tier_2">Tier 2</option>
                <option value="tier_3">Tier 3</option>
              </select>
            </div>
            <div>
              <label class="mb-1 block font-medium">Platform</label>
              <UInput v-model="form.platform_key" placeholder="wordpress / blogger / telegraph" class="w-full" />
            </div>
          </div>
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="mb-1 block font-medium">Anchor Text</label>
              <UInput v-model="form.anchor_text" class="w-full" />
            </div>
            <div>
              <label class="mb-1 block font-medium">Parent Backlink ID (for Tier 2/3)</label>
              <UInput v-model="form.parent_backlink_id" type="number" placeholder="Optional" class="w-full" />
            </div>
          </div>
          <div class="flex justify-end gap-2 pt-2">
            <UButton type="button" color="neutral" variant="outline" size="sm" @click="createModalOpen = false">
              Cancel
            </UButton>
            <UButton type="submit" color="primary" size="sm" :loading="saving">
              Save Backlink Record
            </UButton>
          </div>
        </form>
      </template>
    </UModal>
  </section>
</template>
