<script setup lang="ts">
import { ExternalLink, Link2, Pencil, Plus, RefreshCw } from 'lucide-vue-next'
import type { BacklinkBankListResponse, BacklinkIndexingItem, PaginationMeta } from '~/types/api'
import {
  GOOGLE_STATUS_LABELS,
  INDEXNOW_STATUS_LABELS,
  VERIFICATION_STATUS_LABELS,
  backlinkStatusColor,
  formatBacklinkPlatform,
  formatBacklinkTier,
} from '~/utils/backlinkIndexing'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

const props = defineProps<{
  websiteId: number
  websiteName: string
  highlightBacklinkId?: number | null
}>()

const { request } = useApiClient()

const loading = ref(true)
const errorMessage = ref('')
const items = ref<BacklinkIndexingItem[]>([])
const meta = ref<PaginationMeta>({ page: 1, page_size: 20, total_items: 0, total_pages: 0 })
const tierFilter = ref('')

const createModalOpen = ref(false)
const editingBacklink = ref<BacklinkIndexingItem | null>(null)
const hasDuplicateReviewItems = computed(() =>
  items.value.some(item => item.duplicate_review_required),
)

function openAddModal() {
  editingBacklink.value = null
  createModalOpen.value = true
}

function openEditModal(item: BacklinkIndexingItem) {
  editingBacklink.value = item
  createModalOpen.value = true
}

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

function handleBacklinkSaved(item: BacklinkIndexingItem) {
  if (item.root_website_id === props.websiteId) {
    void loadBacklinkBank(1)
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
          <option value="unclassified">Unclassified</option>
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
        <UButton size="xs" color="primary" @click="openAddModal">
          <Plus class="mr-1 h-3.5 w-3.5" />
          Add Tier Backlinking
        </UButton>
      </div>
    </div>

    <UAlert
      v-if="hasDuplicateReviewItems"
      class="m-4 mb-0"
      color="warning"
      variant="subtle"
      title="Historical duplicate Manual platform backlinks flagged for review"
      description="Multiple historical backlinks exist for the same Manual platform. Review and update the canonical URL as needed; no records were deleted automatically."
    />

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
      description="Published editorial articles, social posts, manual medium links, or registered backlinks will appear here automatically."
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
            <th class="px-4 py-2.5 text-right font-medium">Actions</th>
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
                {{ formatBacklinkTier(item.backlink_tier) }}
              </UBadge>
              <UBadge
                v-if="item.duplicate_review_required"
                color="warning"
                variant="subtle"
                size="xs"
                class="mt-1 block w-fit"
              >
                Duplicate review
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
              <p v-if="item.published_at" class="mt-0.5 text-[11px] text-slate-500">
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
              <p class="text-[11px] text-slate-500">{{ formatBacklinkPlatform(item.platform_key) }}</p>
            </td>
            <td class="px-4 py-2.5 align-top">
              <UBadge :color="statusBadgeColor(item.backlink_verification_status)" variant="subtle" size="xs">
                {{ VERIFICATION_STATUS_LABELS[item.backlink_verification_status] || item.backlink_verification_status.replaceAll('_', ' ') }}
              </UBadge>
              <p v-if="item.http_status" class="mt-0.5 text-[11px] text-slate-500">
                HTTP {{ item.http_status }}
              </p>
            </td>
            <td class="px-4 py-2.5 align-top">
              <UBadge :color="statusBadgeColor(item.google_index_status)" variant="subtle" size="xs">
                {{ GOOGLE_STATUS_LABELS[item.google_index_status] || item.google_index_status.replaceAll('_', ' ') }}
              </UBadge>
              <p v-if="item.gsc_coverage_state" class="mt-0.5 text-[10px] text-slate-500">
                {{ item.gsc_coverage_state }}
              </p>
            </td>
            <td class="px-4 py-2.5 align-top">
              <UBadge :color="statusBadgeColor(item.indexnow_status)" variant="subtle" size="xs">
                {{ INDEXNOW_STATUS_LABELS[item.indexnow_status] || item.indexnow_status.replaceAll('_', ' ') }}
              </UBadge>
            </td>
            <td class="px-4 py-2.5 align-top text-[11px] text-slate-500">
              <p>{{ formatDateTime(item.last_checked_at) }}</p>
              <p v-if="item.next_scheduled_check_at" class="mt-0.5 text-[10px]">
                Next: {{ formatDateTime(item.next_scheduled_check_at) }}
              </p>
            </td>
            <td class="px-4 py-2.5 align-top text-right whitespace-nowrap">
              <UButton
                v-if="item.can_edit_url"
                size="xs"
                color="neutral"
                variant="outline"
                @click="openEditModal(item)"
              >
                <Pencil class="mr-1 h-3 w-3" />
                Edit URL
              </UButton>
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

    <AddBacklinkModal
      v-model:open="createModalOpen"
      :default-website-id="websiteId"
      :fallback-website="{ id: websiteId, name: websiteName }"
      :editing-backlink="editingBacklink"
      @saved="handleBacklinkSaved"
    />
  </section>
</template>
