<script setup lang="ts">
import {
  CheckCircle2,
  Download,
  Globe,
  KeyRound,
  Pencil,
  Plus,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
  Upload,
} from 'lucide-vue-next'
import type {
  GeneralIndexingSettings,
  GoogleIndexingConfig,
  HostVerificationResult,
  IndexingIntegrationsOverview,
  IndexNowConfig,
  TwoindexIntegrationSettings,
} from '~/types/api'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

const { request } = useApiClient()
const toast = useToast()

const loading = ref(true)
const errorMessage = ref('')
const overview = ref<IndexingIntegrationsOverview | null>(null)
const twoindexProjectId = ref('')
const savingTwoindex = ref(false)
const testingTwoindex = ref(false)
const twoindexTestResult = ref<{ status: string; message: string } | null>(null)

const parsedTwoindexProjectId = computed(() => {
  const raw = twoindexProjectId.value.trim()
  return raw ? Number(raw) : null
})
const invalidTwoindexProjectId = computed(() => {
  const id = parsedTwoindexProjectId.value
  return id !== null && (!Number.isSafeInteger(id) || id < 1)
})

// General settings form
const savingGeneral = ref(false)
const generalForm = ref<GeneralIndexingSettings>({
  max_urls_per_run: 10,
  requests_per_day: 200,
  background_concurrency: 1,
  recheck_frequency_hours: 24,
  max_monitoring_days: 30,
  auto_processing_enabled: false,
  skip_already_indexed: true,
  retry_limit: 3,
})

// IndexNow modal state
const indexNowModalOpen = ref(false)
const editingIndexNowId = ref<number | null>(null)
const savingIndexNow = ref(false)
const verifyingIndexNowId = ref<number | null>(null)
const indexNowForm = ref({
  name: '',
  hostname: '',
  indexnow_key: '',
  key_location: '',
  api_endpoint: 'https://api.indexnow.org/indexnow',
  is_enabled: true,
})
const expandedInstructionsId = ref<number | null>(null)

// Google Search Console modal state
const googleModalOpen = ref(false)
const editingGoogleId = ref<number | null>(null)
const savingGoogle = ref(false)
const testingGoogleId = ref<number | null>(null)
const uploadingGoogleJsonId = ref<number | null>(null)
const googleForm = ref({
  name: '',
  auth_mode: 'website_reuse' as 'website_reuse' | 'service_account' | 'oauth',
  source_website_id: '' as string,
  property_url: '',
  service_account_json: '',
  oauth_refresh_token: '',
  oauth_client_id: '',
  oauth_client_secret: '',
  oauth_account_email: '',
  is_enabled: true,
})

function syncOverview(data: IndexingIntegrationsOverview) {
  overview.value = data
  generalForm.value = { ...data.general }
  twoindexProjectId.value = String(data.twoindex?.project_id ?? '')
}

async function loadOverview() {
  loading.value = true
  errorMessage.value = ''
  try {
    const data = await request<IndexingIntegrationsOverview>('/api/v1/indexing-integrations')
    syncOverview(data)
  }
  catch (err) {
    errorMessage.value = extractErrorMessage(err, 'Could not load Indexing Integrations.')
  }
  finally {
    loading.value = false
  }
}

function generateClientSideHexKey(): string {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
}

function openCreateIndexNow() {
  editingIndexNowId.value = null
  const key = generateClientSideHexKey()
  indexNowForm.value = {
    name: '',
    hostname: '',
    indexnow_key: key,
    key_location: '',
    api_endpoint: 'https://api.indexnow.org/indexnow',
    is_enabled: true,
  }
  indexNowModalOpen.value = true
}

function openEditIndexNow(cfg: IndexNowConfig) {
  editingIndexNowId.value = cfg.id
  indexNowForm.value = {
    name: cfg.name,
    hostname: cfg.hostname,
    indexnow_key: cfg.indexnow_key,
    key_location: cfg.key_location,
    api_endpoint: cfg.api_endpoint || 'https://api.indexnow.org/indexnow',
    is_enabled: cfg.is_enabled,
  }
  indexNowModalOpen.value = true
}

function fillRandomKeyInModal() {
  const key = generateClientSideHexKey()
  indexNowForm.value.indexnow_key = key
  if (indexNowForm.value.hostname.trim()) {
    const host = indexNowForm.value.hostname.trim().replace(/^https?:\/\//i, '').split('/')[0]
    indexNowForm.value.key_location = `https://${host}/${key}.txt`
  }
}

async function saveIndexNow() {
  savingIndexNow.value = true
  try {
    const payload = {
      name: indexNowForm.value.name.trim(),
      hostname: indexNowForm.value.hostname.trim(),
      indexnow_key: indexNowForm.value.indexnow_key.trim() || null,
      key_location: indexNowForm.value.key_location.trim() || null,
      api_endpoint: indexNowForm.value.api_endpoint.trim() || 'https://api.indexnow.org/indexnow',
      is_enabled: indexNowForm.value.is_enabled,
    }
    if (editingIndexNowId.value === null) {
      await request('/api/v1/indexing-integrations/indexnow', { method: 'POST', body: payload })
      toast.add({ title: 'IndexNow host configuration saved', color: 'success' })
    }
    else {
      await request(`/api/v1/indexing-integrations/indexnow/${editingIndexNowId.value}`, {
        method: 'PATCH',
        body: payload,
      })
      toast.add({ title: 'IndexNow host configuration updated', color: 'success' })
    }
    indexNowModalOpen.value = false
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Could not save IndexNow configuration',
      description: extractErrorMessage(err, 'Check hostname and key details.'),
      color: 'error',
    })
  }
  finally {
    savingIndexNow.value = false
  }
}

async function regenerateKey(cfg: IndexNowConfig) {
  try {
    await request(`/api/v1/indexing-integrations/indexnow/${cfg.id}/generate-key`, { method: 'POST' })
    toast.add({ title: 'Generated new IndexNow key', color: 'success' })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Could not regenerate key',
      description: extractErrorMessage(err, 'Key regeneration failed.'),
      color: 'error',
    })
  }
}

function downloadKeyFile(cfg: IndexNowConfig) {
  const blob = new Blob([cfg.indexnow_key], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${cfg.indexnow_key}.txt`
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}

async function verifyHost(cfg: IndexNowConfig) {
  verifyingIndexNowId.value = cfg.id
  try {
    const res = await request<HostVerificationResult>(
      `/api/v1/indexing-integrations/indexnow/${cfg.id}/verify`,
      { method: 'POST' },
    )
    toast.add({
      title: res.status === 'verified' ? 'Host verified' : `Verification: ${res.status}`,
      description: res.error_message || `Verified ${res.key_location}`,
      color: res.status === 'verified' ? 'success' : 'warning',
    })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Verification failed',
      description: extractErrorMessage(err, 'Could not verify IndexNow host file.'),
      color: 'error',
    })
  }
  finally {
    verifyingIndexNowId.value = null
  }
}

async function toggleIndexNowEnabled(cfg: IndexNowConfig) {
  try {
    await request(`/api/v1/indexing-integrations/indexnow/${cfg.id}`, {
      method: 'PATCH',
      body: { is_enabled: !cfg.is_enabled },
    })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Toggle failed',
      description: extractErrorMessage(err, 'Could not update status.'),
      color: 'error',
    })
  }
}

async function deleteIndexNow(cfg: IndexNowConfig) {
  try {
    await request(`/api/v1/indexing-integrations/indexnow/${cfg.id}`, { method: 'DELETE' })
    toast.add({ title: 'IndexNow configuration removed', color: 'success' })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Delete failed',
      description: extractErrorMessage(err, 'Could not remove IndexNow configuration.'),
      color: 'error',
    })
  }
}

// Google Search Console configs
function openCreateGoogle() {
  editingGoogleId.value = null
  const firstSite = overview.value?.reusable_websites.find(w => w.gsc_service_account_configured)
  googleForm.value = {
    name: '',
    auth_mode: firstSite ? 'website_reuse' : 'service_account',
    source_website_id: firstSite ? String(firstSite.id) : '',
    property_url: firstSite?.gsc_property_url || '',
    service_account_json: '',
    oauth_refresh_token: '',
    oauth_client_id: '',
    oauth_client_secret: '',
    oauth_account_email: '',
    is_enabled: true,
  }
  googleModalOpen.value = true
}

function openEditGoogle(cfg: GoogleIndexingConfig) {
  editingGoogleId.value = cfg.id
  googleForm.value = {
    name: cfg.name,
    auth_mode: (cfg.auth_mode as 'website_reuse' | 'service_account' | 'oauth') || 'website_reuse',
    source_website_id: cfg.source_website_id ? String(cfg.source_website_id) : '',
    property_url: cfg.property_url || '',
    service_account_json: '',
    oauth_refresh_token: '',
    oauth_client_id: '',
    oauth_client_secret: '',
    oauth_account_email: '',
    is_enabled: cfg.is_enabled,
  }
  googleModalOpen.value = true
}

async function saveGoogleConfig() {
  savingGoogle.value = true
  try {
    const body: Record<string, unknown> = {
      name: googleForm.value.name.trim(),
      auth_mode: googleForm.value.auth_mode,
      property_url: googleForm.value.property_url.trim() || null,
      is_enabled: googleForm.value.is_enabled,
    }
    if (googleForm.value.auth_mode === 'website_reuse') {
      body.source_website_id = googleForm.value.source_website_id
        ? Number(googleForm.value.source_website_id)
        : null
    }
    if (googleForm.value.auth_mode === 'service_account' && googleForm.value.service_account_json.trim()) {
      body.service_account_json = googleForm.value.service_account_json.trim()
    }
    if (googleForm.value.auth_mode === 'oauth' && googleForm.value.oauth_refresh_token.trim()) {
      body.oauth_refresh_token = googleForm.value.oauth_refresh_token.trim()
      body.oauth_client_id = googleForm.value.oauth_client_id.trim() || null
      body.oauth_client_secret = googleForm.value.oauth_client_secret.trim() || null
      body.oauth_account_email = googleForm.value.oauth_account_email.trim() || null
    }

    if (editingGoogleId.value === null) {
      await request('/api/v1/indexing-integrations/google', { method: 'POST', body })
      toast.add({ title: 'Search Console configuration created', color: 'success' })
    }
    else {
      await request(`/api/v1/indexing-integrations/google/${editingGoogleId.value}`, {
        method: 'PATCH',
        body,
      })
      toast.add({ title: 'Search Console configuration updated', color: 'success' })
    }
    googleModalOpen.value = false
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Could not save Google Search Console config',
      description: extractErrorMessage(err, 'Verify property URL and credentials.'),
      color: 'error',
    })
  }
  finally {
    savingGoogle.value = false
  }
}

async function handleGoogleFileUpload(cfg: GoogleIndexingConfig, event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploadingGoogleJsonId.value = cfg.id
  try {
    const formData = new FormData()
    formData.append('file', file)
    await request(`/api/v1/indexing-integrations/google/${cfg.id}/upload-service-account`, {
      method: 'POST',
      body: formData,
    })
    toast.add({ title: 'Encrypted service-account JSON uploaded', color: 'success' })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Upload failed',
      description: extractErrorMessage(err, 'Could not upload service-account JSON.'),
      color: 'error',
    })
  }
  finally {
    uploadingGoogleJsonId.value = null
  }
}

async function testGoogleConfig(cfg: GoogleIndexingConfig) {
  testingGoogleId.value = cfg.id
  try {
    const updated = await request<GoogleIndexingConfig>(
      `/api/v1/indexing-integrations/google/${cfg.id}/test`,
      { method: 'POST' },
    )
    toast.add({
      title: 'Search Console connected',
      description: updated.last_verification_message || 'Verified authorized property access.',
      color: 'success',
    })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Connection test failed',
      description: extractErrorMessage(err, 'Could not verify Search Console property access.'),
      color: 'error',
    })
    await loadOverview()
  }
  finally {
    testingGoogleId.value = null
  }
}

async function selectPropertyForConfig(cfg: GoogleIndexingConfig, propUrl: string) {
  try {
    await request(`/api/v1/indexing-integrations/google/${cfg.id}`, {
      method: 'PATCH',
      body: { property_url: propUrl },
    })
    await testGoogleConfig(cfg)
  }
  catch (err) {
    toast.add({
      title: 'Could not assign property',
      description: extractErrorMessage(err, 'Failed to select property.'),
      color: 'error',
    })
  }
}

async function toggleGoogleEnabled(cfg: GoogleIndexingConfig) {
  try {
    await request(`/api/v1/indexing-integrations/google/${cfg.id}`, {
      method: 'PATCH',
      body: { is_enabled: !cfg.is_enabled },
    })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Toggle failed',
      description: extractErrorMessage(err, 'Could not update Google config status.'),
      color: 'error',
    })
  }
}

async function deleteGoogle(cfg: GoogleIndexingConfig) {
  try {
    await request(`/api/v1/indexing-integrations/google/${cfg.id}`, { method: 'DELETE' })
    toast.add({ title: 'Search Console configuration deleted', color: 'success' })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Delete failed',
      description: extractErrorMessage(err, 'Could not delete Search Console configuration.'),
      color: 'error',
    })
  }
}

async function saveGeneralSettings() {
  savingGeneral.value = true
  try {
    const updated = await request<GeneralIndexingSettings>('/api/v1/indexing-integrations/general', {
      method: 'PUT',
      body: generalForm.value,
    })
    generalForm.value = { ...updated }
    toast.add({ title: 'Indexing settings saved', color: 'success' })
  }
  catch (err) {
    toast.add({
      title: 'Could not save general indexing settings',
      description: extractErrorMessage(err, 'Check numeric bounds and retry.'),
      color: 'error',
    })
  }
  finally {
    savingGeneral.value = false
  }
}

async function saveTwoindexProject() {
  if (invalidTwoindexProjectId.value || !overview.value) return
  savingTwoindex.value = true
  try {
    const updated = await request<TwoindexIntegrationSettings>('/api/v1/indexing-integrations/twoindex', {
      method: 'PUT',
      body: { project_id: parsedTwoindexProjectId.value },
    })
    overview.value.twoindex = updated
    twoindexProjectId.value = String(updated.project_id ?? '')
    twoindexTestResult.value = null
    toast.add({ title: '2index settings saved', color: 'success' })
  }
  catch (err) {
    toast.add({
      title: 'Could not save 2index settings',
      description: extractErrorMessage(err, 'Check the project ID and try again.'),
      color: 'error',
    })
  }
  finally {
    savingTwoindex.value = false
  }
}

async function testTwoindexConnection() {
  testingTwoindex.value = true
  twoindexTestResult.value = null
  try {
    twoindexTestResult.value = await request<{ status: string; message: string }>(
      '/api/v1/indexing-integrations/twoindex/test', { method: 'POST' },
    )
  }
  catch (err) {
    twoindexTestResult.value = {
      status: 'failed',
      message: extractErrorMessage(err, 'Could not test the 2index project.'),
    }
  }
  finally {
    testingTwoindex.value = false
  }
}

onMounted(() => {
  void loadOverview()
})
</script>

<template>
  <section id="indexing-integrations" class="rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
    <div class="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-3.5 dark:border-slate-800">
      <div>
        <h2 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
          Indexing Integrations
        </h2>
        <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
          Centralized IndexNow host ownership verification, Google Search Console properties, and background indexing limits.
        </p>
      </div>
      <UButton
        color="neutral"
        variant="ghost"
        size="xs"
        :loading="loading"
        @click="loadOverview"
      >
        <RefreshCw class="mr-1 h-3.5 w-3.5" />
        Refresh
      </UButton>
    </div>

    <div v-if="loading && !overview" class="p-5">
      <USkeleton class="h-32 w-full" />
    </div>

    <AppErrorState
      v-else-if="errorMessage"
      class="m-4"
      title="Could not load Indexing Integrations"
      :message="errorMessage"
      retryable
      @retry="loadOverview"
    />

    <div v-else-if="overview" class="space-y-6 p-5">
      <!-- 1. IndexNow Host Configurations -->
      <div class="space-y-3 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 class="flex items-center gap-1.5 text-sm font-semibold text-slate-900 dark:text-slate-100">
              <KeyRound class="h-4 w-4 text-teal-600" />
              IndexNow Host Configurations
            </h3>
            <p class="mt-0.5 text-xs text-slate-500">
              IndexNow keys are public ownership verification tokens hosted on each publishing host. Only verified hosts receive URL submissions.
            </p>
          </div>
          <UButton color="primary" size="xs" @click="openCreateIndexNow">
            <Plus class="mr-1 h-3.5 w-3.5" />
            Add IndexNow Host
          </UButton>
        </div>

        <div v-if="!overview.indexnow_configs.length" class="rounded-md bg-slate-50 px-4 py-3 text-xs text-slate-500 dark:bg-slate-950/60">
          No IndexNow host configurations added yet. Add a WordPress or custom publishing host to verify its public key file.
        </div>

        <div v-else class="space-y-3">
          <div
            v-for="cfg in overview.indexnow_configs"
            :key="cfg.id"
            class="rounded-md border border-slate-200 p-3 text-xs dark:border-slate-800"
          >
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div class="space-y-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-semibold text-slate-900 dark:text-slate-100">{{ cfg.name }}</span>
                  <span class="font-mono text-[11px] text-slate-500">{{ cfg.hostname }}</span>
                  <UBadge
                    :color="cfg.host_verification_status === 'verified' ? 'success' : cfg.host_verification_status === 'unverified' ? 'neutral' : 'error'"
                    variant="subtle"
                    size="xs"
                  >
                    {{ cfg.host_verification_status }}
                  </UBadge>
                  <UBadge :color="cfg.is_enabled ? 'primary' : 'neutral'" variant="soft" size="xs">
                    {{ cfg.is_enabled ? 'Enabled' : 'Disabled' }}
                  </UBadge>
                </div>
                <p class="font-mono text-[11px] text-slate-500">
                  Key: {{ cfg.indexnow_key }} · Key file: {{ cfg.key_location }}
                </p>
                <p class="text-[11px] text-slate-500">
                  Endpoint: {{ cfg.api_endpoint }} · Last verified: {{ formatDateTime(cfg.last_verified_at) }}
                  <span v-if="cfg.last_verification_message"> — {{ cfg.last_verification_message }}</span>
                </p>
              </div>

              <div class="flex flex-wrap items-center gap-1.5">
                <UButton size="xs" color="neutral" variant="outline" @click="regenerateKey(cfg)">
                  Generate Key
                </UButton>
                <UButton size="xs" color="neutral" variant="outline" @click="downloadKeyFile(cfg)">
                  <Download class="mr-1 h-3 w-3" />
                  Download Key File
                </UButton>
                <UButton
                  size="xs"
                  color="primary"
                  variant="soft"
                  :loading="verifyingIndexNowId === cfg.id"
                  @click="verifyHost(cfg)"
                >
                  <ShieldCheck class="mr-1 h-3 w-3" />
                  Verify Host
                </UButton>
                <UButton
                  size="xs"
                  color="neutral"
                  variant="ghost"
                  @click="expandedInstructionsId = expandedInstructionsId === cfg.id ? null : cfg.id"
                >
                  Instructions
                </UButton>
                <UButton size="xs" color="neutral" variant="ghost" @click="toggleIndexNowEnabled(cfg)">
                  {{ cfg.is_enabled ? 'Disable' : 'Enable' }}
                </UButton>
                <UButton size="xs" color="neutral" variant="ghost" @click="openEditIndexNow(cfg)">
                  <Pencil class="h-3.5 w-3.5" />
                </UButton>
                <UButton size="xs" color="error" variant="ghost" @click="deleteIndexNow(cfg)">
                  <Trash2 class="h-3.5 w-3.5" />
                </UButton>
              </div>
            </div>

            <div
              v-if="expandedInstructionsId === cfg.id && cfg.instructions.length"
              class="mt-2.5 rounded bg-slate-50 p-2.5 text-[11px] text-slate-600 dark:bg-slate-950/60 dark:text-slate-300"
            >
              <p class="mb-1 font-semibold">Host Verification Setup Steps</p>
              <ol class="list-decimal space-y-0.5 pl-4">
                <li v-for="(step, idx) in cfg.instructions" :key="idx">{{ step }}</li>
              </ol>
            </div>
          </div>
        </div>
      </div>

      <!-- 2. Google Search Console Properties -->
      <div class="space-y-3 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 class="flex items-center gap-1.5 text-sm font-semibold text-slate-900 dark:text-slate-100">
              <Globe class="h-4 w-4 text-teal-600" />
              Google Search Console Configurations
            </h3>
            <p class="mt-0.5 text-xs text-slate-500">
              Authorize publishing hosts via existing Website credentials, encrypted Service-Account JSON, or Google OAuth. URLs without an authorized property are marked Not Verifiable.
            </p>
          </div>
          <UButton color="primary" size="xs" @click="openCreateGoogle">
            <Plus class="mr-1 h-3.5 w-3.5" />
            Add Search Console Property
          </UButton>
        </div>

        <div v-if="!overview.google_configs.length" class="rounded-md bg-slate-50 px-4 py-3 text-xs text-slate-500 dark:bg-slate-950/60">
          No centralized Search Console integrations configured yet. Existing verified Websites remain usable automatically, or add publishing host properties here.
        </div>

        <div v-else class="space-y-3">
          <div
            v-for="cfg in overview.google_configs"
            :key="cfg.id"
            class="rounded-md border border-slate-200 p-3 text-xs dark:border-slate-800"
          >
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div class="space-y-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-semibold text-slate-900 dark:text-slate-100">{{ cfg.name }}</span>
                  <UBadge color="neutral" variant="subtle" size="xs">{{ cfg.auth_mode }}</UBadge>
                  <UBadge
                    :color="cfg.connection_status === 'connected' ? 'success' : cfg.connection_status === 'not_tested' ? 'neutral' : 'error'"
                    variant="subtle"
                    size="xs"
                  >
                    {{ cfg.connection_status }}
                  </UBadge>
                  <UBadge :color="cfg.has_credentials ? 'info' : 'warning'" variant="soft" size="xs">
                    {{ cfg.has_credentials ? (cfg.account_label || 'Encrypted Credentials Stored') : 'Credentials Missing' }}
                  </UBadge>
                </div>
                <p class="text-[11px] text-slate-500">
                  Property: <span class="font-mono">{{ cfg.property_url || 'Not selected (click Test Connection to discover properties)' }}</span>
                  <span v-if="cfg.property_type"> ({{ cfg.property_type }})</span>
                  <span v-if="cfg.source_website_name"> · Reusing Website: {{ cfg.source_website_name }}</span>
                </p>
                <p v-if="cfg.last_verification_message" class="text-[11px] text-slate-500">
                  {{ cfg.last_verification_message }} ({{ formatDateTime(cfg.last_verified_at) }})
                </p>
                <div v-if="cfg.available_properties.length" class="flex flex-wrap items-center gap-1.5 pt-1">
                  <span class="text-[11px] font-medium text-slate-600 dark:text-slate-300">Accessible properties:</span>
                  <button
                    v-for="prop in cfg.available_properties"
                    :key="prop.siteUrl"
                    type="button"
                    class="rounded border px-2 py-0.5 font-mono text-[10px]"
                    :class="cfg.property_url === prop.siteUrl
                      ? 'border-teal-600 bg-teal-50 text-teal-800 dark:bg-teal-950/60 dark:text-teal-200'
                      : 'border-slate-300 text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300'"
                    @click="selectPropertyForConfig(cfg, prop.siteUrl)"
                  >
                    {{ prop.siteUrl }} ({{ prop.permissionLevel }})
                  </button>
                </div>
              </div>

              <div class="flex flex-wrap items-center gap-1.5">
                <label class="inline-flex cursor-pointer items-center gap-1 rounded border border-slate-300 px-2 py-1 text-[11px] font-medium hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800">
                  <Upload class="h-3 w-3" />
                  <span>{{ uploadingGoogleJsonId === cfg.id ? 'Uploading…' : 'Upload SA JSON' }}</span>
                  <input
                    type="file"
                    accept=".json,application/json"
                    class="hidden"
                    @change="handleGoogleFileUpload(cfg, $event)"
                  >
                </label>
                <UButton
                  size="xs"
                  color="primary"
                  variant="soft"
                  :loading="testingGoogleId === cfg.id"
                  @click="testGoogleConfig(cfg)"
                >
                  <CheckCircle2 class="mr-1 h-3 w-3" />
                  Test & Verify Property
                </UButton>
                <UButton size="xs" color="neutral" variant="ghost" @click="toggleGoogleEnabled(cfg)">
                  {{ cfg.is_enabled ? 'Disable' : 'Enable' }}
                </UButton>
                <UButton size="xs" color="neutral" variant="ghost" @click="openEditGoogle(cfg)">
                  <Pencil class="h-3.5 w-3.5" />
                </UButton>
                <UButton size="xs" color="error" variant="ghost" @click="deleteGoogle(cfg)">
                  <Trash2 class="h-3.5 w-3.5" />
                </UButton>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div v-if="overview.twoindex" id="twoindex" class="space-y-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h3 class="flex items-center gap-1.5 text-sm font-semibold text-slate-900 dark:text-slate-100">
              <Globe class="h-4 w-4 text-teal-600" />
              2index
            </h3>
            <p class="mt-0.5 text-xs text-slate-500">
              Send verified backlinks to an existing 2index project that accepts external links.
            </p>
          </div>
          <UBadge :color="overview.twoindex.environment_enabled ? 'success' : 'neutral'" variant="subtle" size="xs">
            {{ overview.twoindex.environment_enabled ? 'Enabled in environment' : 'Disabled in environment' }}
          </UBadge>
        </div>

        <p class="text-xs text-slate-500">
          Set <code>TWO_INDEX_ENABLED</code> in the server environment to turn this integration on or off.
          The <code>TWO_INDEX_API_TOKEN</code> is {{ overview.twoindex.token_configured ? 'configured' : 'missing' }}.
        </p>

        <form class="flex flex-wrap items-end gap-2" @submit.prevent="saveTwoindexProject">
          <UFormField label="2index project ID" name="twoindex-project-id" size="sm" :error="invalidTwoindexProjectId ? 'Enter a positive whole number.' : undefined">
            <UInput v-model="twoindexProjectId" inputmode="numeric" pattern="[0-9]*" placeholder="Project ID" />
          </UFormField>
          <UButton
            type="submit"
            color="primary"
            size="sm"
            :loading="savingTwoindex"
            :disabled="invalidTwoindexProjectId || parsedTwoindexProjectId === overview.twoindex.project_id || testingTwoindex"
          >
            Save Project
          </UButton>
          <UButton
            type="button"
            color="neutral"
            variant="outline"
            size="sm"
            :loading="testingTwoindex"
            :disabled="!overview.twoindex.ready || savingTwoindex || parsedTwoindexProjectId !== overview.twoindex.project_id"
            @click="testTwoindexConnection"
          >
            Test Connection
          </UButton>
        </form>
        <p v-if="twoindexTestResult" class="text-xs" role="status">
          {{ twoindexTestResult.message }}
        </p>
      </div>

      <!-- General Indexing Settings -->
      <div class="space-y-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 class="flex items-center gap-1.5 text-sm font-semibold text-slate-900 dark:text-slate-100">
              <SlidersHorizontal class="h-4 w-4 text-teal-600" />
              General Backlink Indexing Limits
            </h3>
            <p class="mt-0.5 text-xs text-slate-500">
              Control batch size (recommended initial limit: 10), daily quota ceiling, monitoring window, and automatic background rules.
            </p>
          </div>
          <UButton color="primary" size="xs" :loading="savingGeneral" @click="saveGeneralSettings">
            Save Indexing Settings
          </UButton>
        </div>

        <div class="grid grid-cols-1 gap-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <label class="mb-1 block font-medium">Maximum URLs Per Run</label>
            <UInput v-model.number="generalForm.max_urls_per_run" type="number" :min="1" :max="200" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Requests Per Day Quota</label>
            <UInput v-model.number="generalForm.requests_per_day" type="number" :min="1" :max="2000" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Background Concurrency</label>
            <UInput v-model.number="generalForm.background_concurrency" type="number" :min="1" :max="5" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Recheck Frequency (hours)</label>
            <UInput v-model.number="generalForm.recheck_frequency_hours" type="number" :min="1" :max="720" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Max Monitoring Duration (days)</label>
            <UInput v-model.number="generalForm.max_monitoring_days" type="number" :min="1" :max="365" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Retry Limit</label>
            <UInput v-model.number="generalForm.retry_limit" type="number" :min="0" :max="10" />
          </div>
          <div class="flex items-center gap-2 pt-5">
            <USwitch v-model="generalForm.skip_already_indexed" />
            <span>Skip Already Indexed URLs</span>
          </div>
          <div class="flex items-center gap-2 pt-5">
            <USwitch v-model="generalForm.auto_processing_enabled" />
            <span>Automatic Processing Enabled</span>
          </div>
        </div>
      </div>
    </div>

    <!-- IndexNow Modal -->
    <UModal
      v-model:open="indexNowModalOpen"
      :title="editingIndexNowId === null ? 'Add IndexNow Host Configuration' : 'Edit IndexNow Host Configuration'"
    >
      <template #body>
        <form class="space-y-3 text-xs" @submit.prevent="saveIndexNow">
          <div>
            <label class="mb-1 block font-medium">Configuration Name *</label>
            <UInput v-model="indexNowForm.name" placeholder="e.g., WP Main PBN Host" required class="w-full" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Publishing Hostname *</label>
            <UInput v-model="indexNowForm.hostname" placeholder="blog.example.com" required class="w-full" />
          </div>
          <div>
            <div class="mb-1 flex items-center justify-between">
              <label class="font-medium">IndexNow Key *</label>
              <UButton type="button" size="xs" color="neutral" variant="ghost" @click="fillRandomKeyInModal">
                Generate Key
              </UButton>
            </div>
            <UInput v-model="indexNowForm.indexnow_key" class="w-full font-mono" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Key File Location (defaults to https://host/key.txt)</label>
            <UInput v-model="indexNowForm.key_location" placeholder="https://blog.example.com/<key>.txt" class="w-full font-mono" />
          </div>
          <div>
            <label class="mb-1 block font-medium">API Endpoint</label>
            <UInput v-model="indexNowForm.api_endpoint" class="w-full font-mono" />
          </div>
          <label class="flex items-center gap-2">
            <USwitch v-model="indexNowForm.is_enabled" />
            <span>Enabled</span>
          </label>
          <div class="flex justify-end gap-2 pt-2">
            <UButton type="button" color="neutral" variant="outline" size="sm" @click="indexNowModalOpen = false">
              Cancel
            </UButton>
            <UButton type="submit" color="primary" size="sm" :loading="savingIndexNow">
              Save Configuration
            </UButton>
          </div>
        </form>
      </template>
    </UModal>

    <!-- Google Search Console Modal -->
    <UModal
      v-model:open="googleModalOpen"
      :title="editingGoogleId === null ? 'Add Google Search Console Integration' : 'Edit Search Console Integration'"
    >
      <template #body>
        <form class="space-y-3 text-xs" @submit.prevent="saveGoogleConfig">
          <div>
            <label class="mb-1 block font-medium">Configuration Name *</label>
            <UInput v-model="googleForm.name" placeholder="e.g., Publishing Blog GSC" required class="w-full" />
          </div>
          <div>
            <label class="mb-1 block font-medium">Credential Mode</label>
            <select
              v-model="googleForm.auth_mode"
              class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
            >
              <option value="website_reuse">Reuse Existing Website Service Account</option>
              <option value="service_account">Dedicated Service-Account JSON</option>
              <option value="oauth">Google OAuth Refresh Token</option>
            </select>
          </div>

          <div v-if="googleForm.auth_mode === 'website_reuse'">
            <label class="mb-1 block font-medium">Source Website *</label>
            <select
              v-model="googleForm.source_website_id"
              class="h-9 w-full rounded-md border border-slate-200 bg-white px-2.5 dark:border-slate-700 dark:bg-slate-950"
            >
              <option value="">Select website</option>
              <option
                v-for="site in overview?.reusable_websites || []"
                :key="site.id"
                :value="String(site.id)"
              >
                {{ site.name }} ({{ site.gsc_service_account_configured ? 'Key Configured' : 'No Key' }})
              </option>
            </select>
          </div>

          <div v-else-if="googleForm.auth_mode === 'service_account'">
            <label class="mb-1 block font-medium">Service-Account JSON (encrypted at rest; leave empty to keep existing)</label>
            <textarea
              v-model="googleForm.service_account_json"
              rows="4"
              placeholder='{"type":"service_account",...}'
              class="w-full rounded-md border border-slate-200 p-2 font-mono text-[11px] dark:border-slate-700 dark:bg-slate-950"
            />
          </div>

          <div v-else class="space-y-2">
            <div>
              <label class="mb-1 block font-medium">Authorized Account Email (optional label)</label>
              <UInput v-model="googleForm.oauth_account_email" placeholder="owner@gmail.com" class="w-full" />
            </div>
            <div>
              <label class="mb-1 block font-medium">OAuth Refresh Token (encrypted at rest)</label>
              <UInput v-model="googleForm.oauth_refresh_token" type="password" autocomplete="off" class="w-full" />
            </div>
            <div class="grid grid-cols-2 gap-2">
              <div>
                <label class="mb-1 block font-medium">Client ID (optional if in .env)</label>
                <UInput v-model="googleForm.oauth_client_id" class="w-full" />
              </div>
              <div>
                <label class="mb-1 block font-medium">Client Secret (optional)</label>
                <UInput v-model="googleForm.oauth_client_secret" type="password" autocomplete="off" class="w-full" />
              </div>
            </div>
          </div>

          <div>
            <label class="mb-1 block font-medium">Property URL (Domain sc-domain:example.com or https://example.com/)</label>
            <UInput v-model="googleForm.property_url" placeholder="sc-domain:example.com or https://blog.example.com/" class="w-full font-mono" />
          </div>
          <label class="flex items-center gap-2">
            <USwitch v-model="googleForm.is_enabled" />
            <span>Enabled</span>
          </label>
          <div class="flex justify-end gap-2 pt-2">
            <UButton type="button" color="neutral" variant="outline" size="sm" @click="googleModalOpen = false">
              Cancel
            </UButton>
            <UButton type="submit" color="primary" size="sm" :loading="savingGoogle">
              Save Property Integration
            </UButton>
          </div>
        </form>
      </template>
    </UModal>
  </section>
</template>
