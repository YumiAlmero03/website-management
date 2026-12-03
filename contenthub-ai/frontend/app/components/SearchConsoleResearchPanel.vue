<script setup lang="ts">
import { RefreshCw } from 'lucide-vue-next'
import { extractErrorMessage } from '~/utils/format'

const props = defineProps<{ websiteId: number }>()
const { request } = useApiClient()

interface PerformanceRow {
  id: number
  metric_date: string
  query: string | null
  page_url: string | null
  clicks: number
  impressions: number
  ctr: number
  average_position: number
}

interface PerformanceResult {
  start_date: string
  end_date: string
  state: 'data' | 'no_data' | 'not_loaded'
  cached: boolean
  incomplete_data_note: string
  items: PerformanceRow[]
  meta: { total_items: number; page: number; page_size: number }
}

const ranges = [
  { label: '7 days', value: '7d' },
  { label: '28 days', value: '28d' },
  { label: '90 days', value: '90d' },
  { label: '6 months', value: '6m' },
  { label: '12 months', value: '12m' },
]
const range = ref('90d')
const result = ref<PerformanceResult | null>(null)
const error = ref('')
const loading = ref(false)
let version = 0

async function load(refresh = false, page = 1) {
  const current = ++version
  loading.value = true
  error.value = ''
  const path = `/api/v1/seo/websites/${props.websiteId}/search-console`
  try {
    const response = await request<PerformanceResult>(refresh ? `${path}/refresh` : path, {
      method: refresh ? 'POST' : 'GET',
      query: { range: range.value, page, page_size: 20 },
    })
    if (current === version) result.value = response
  }
  catch (err) {
    if (current === version) error.value = extractErrorMessage(err, 'Could not retrieve Search Console data.')
  }
  finally {
    if (current === version) loading.value = false
  }
}

watch([() => props.websiteId, range], () => {
  result.value = null
  void load()
})
onMounted(() => void load())
</script>

<template>
  <section class="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
    <div class="mb-3 flex flex-wrap items-center justify-between gap-3">
      <h2 class="font-semibold">Search Console performance</h2>
      <div class="flex items-center gap-2">
        <USelect v-model="range" :items="ranges" aria-label="Search Console date range" />
        <UButton color="neutral" variant="outline" :loading="loading" @click="load(true)">
          <RefreshCw class="h-4 w-4" /> Refresh Search Console
        </UButton>
      </div>
    </div>
    <UAlert v-if="error" color="warning" title="Search Console unavailable" :description="error" />
    <p v-else-if="loading && !result" class="text-sm text-slate-500" role="status">Loading Search Console…</p>
    <p v-else-if="result?.state === 'not_loaded'" class="text-sm text-slate-500">
      No saved data for this range. Select Refresh Search Console to retrieve it.
    </p>
    <p v-if="result?.state === 'no_data'" class="text-sm text-slate-500" role="status">
      Google returned no performance rows for {{ result.start_date }} to {{ result.end_date }}.
    </p>
    <template v-if="result?.state === 'data'">
      <p class="mb-2 text-sm text-slate-500" role="status">
        {{ result.meta.total_items.toLocaleString() }} rows · {{ result.start_date }} to {{ result.end_date }} (PT)
        <span v-if="result.cached"> · Saved results</span>
      </p>
      <div class="overflow-x-auto">
        <table class="w-full text-left text-sm" aria-label="Google Search Console performance">
          <thead>
            <tr class="border-b border-default text-muted">
              <th scope="col" class="p-2">Date</th>
              <th scope="col" class="p-2">Query</th>
              <th scope="col" class="p-2">Page</th>
              <th scope="col" class="p-2 text-right">Clicks</th>
              <th scope="col" class="p-2 text-right">Impressions</th>
              <th scope="col" class="p-2 text-right">CTR</th>
              <th scope="col" class="p-2 text-right">Average position</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in result.items" :key="row.id" class="border-b border-default">
              <td class="whitespace-nowrap p-2">{{ row.metric_date }}</td>
              <td class="p-2">{{ row.query ?? '—' }}</td>
              <td class="max-w-72 break-all p-2">{{ row.page_url ?? '—' }}</td>
              <td class="p-2 text-right tabular-nums">{{ row.clicks.toLocaleString() }}</td>
              <td class="p-2 text-right tabular-nums">{{ row.impressions.toLocaleString() }}</td>
              <td class="p-2 text-right tabular-nums">{{ (row.ctr * 100).toFixed(1) }}%</td>
              <td class="p-2 text-right tabular-nums">{{ row.average_position.toFixed(1) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="mt-3 flex flex-wrap items-center justify-between gap-3">
        <p class="max-w-xl text-xs text-slate-500">{{ result.incomplete_data_note }}</p>
        <UPagination
          v-if="result.meta.total_items > result.meta.page_size"
          :page="result.meta.page"
          :items-per-page="result.meta.page_size"
          :total="result.meta.total_items"
          :disabled="loading"
          @update:page="load(false, $event)"
        />
      </div>
    </template>
  </section>
</template>
