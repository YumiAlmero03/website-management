<script setup lang="ts">
import {
  Building2,
  CheckCircle2,
  Copy,
  ExternalLink,
  KeyRound,
  Link2,
  Plus,
  RefreshCw,
  ShieldCheck,
  Unplug,
} from 'lucide-vue-next'
import type {
  SocialIntegrationsOverview,
  SocialOAuthConnectionItem,
  SocialPublishingAccountItem,
} from '~/types/socialIntegrations'
import { getSocialAccountStatusBadge } from '~/types/socialIntegrations'
import type { Medium } from '~/types/mediums'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

const route = useRoute()
const router = useRouter()
const { request } = useApiClient()
const mediumsApi = useMediumsApi()
const toast = useToast()

const loading = ref(true)
const errorMessage = ref<string | null>(null)
const overview = ref<SocialIntegrationsOverview | null>(null)
const socialMediums = ref<Medium[]>([])

const appForm = ref({
  app_id: '',
  app_secret: '',
})
const savingAppCreds = ref(false)

const oauthModalOpen = ref(false)
const reconnectingConn = ref<SocialOAuthConnectionItem | null>(null)
const oauthForm = ref({
  app_id: '',
  app_secret: '',
  redirect_uri: '',
  include_business_pages: true,
})
const startingOauth = ref(false)
const busyConnectionId = ref<number | null>(null)
const busyAccountId = ref<number | null>(null)
const disconnectTarget = ref<SocialOAuthConnectionItem | null>(null)
const disconnecting = ref(false)

const accountSearch = ref('')
const platformFilter = ref('all')

const facebookConnections = computed(() =>
  (overview.value?.oauth_connections ?? []).filter(c => c.platform_key === 'facebook'),
)

const activeFacebookCount = computed(() =>
  facebookConnections.value.filter(c => c.status !== 'disconnected').length,
)

const futureProviders = computed(() =>
  (overview.value?.providers ?? []).filter(p => !p.implemented),
)

const filteredAccounts = computed<SocialPublishingAccountItem[]>(() => {
  const list = overview.value?.publishing_accounts ?? []
  const query = accountSearch.value.trim().toLowerCase()
  return list.filter((acc) => {
    if (platformFilter.value !== 'all' && acc.platform_key !== platformFilter.value) {
      return false
    }
    if (!query) return true
    const bizNames = acc.business_associations.map(b => (b.name || '').toLowerCase()).join(' ')
    const oauthNames = acc.authorizations.map(a => a.oauth_account_name.toLowerCase()).join(' ')
    return (
      acc.account_name.toLowerCase().includes(query)
      || acc.external_account_id.toLowerCase().includes(query)
      || bizNames.includes(query)
      || oauthNames.includes(query)
    )
  })
})

function mediumOptionsFor(platformKey: string) {
  const matching = socialMediums.value.filter(
    m => m.is_active && !m.is_archived && m.platform_key.toLowerCase() === platformKey.toLowerCase(),
  )
  return [
    { label: 'Auto / Platform Default', value: 0 },
    ...matching.map(m => ({ label: `${m.account_name} (${m.platform_name})`, value: m.id })),
  ]
}

async function loadOverview() {
  loading.value = true
  errorMessage.value = null
  try {
    const [ov, medRes] = await Promise.all([
      request<SocialIntegrationsOverview>('/api/v1/social-integrations/overview'),
      mediumsApi.list({ category: 'social' }),
    ])
    overview.value = ov
    socialMediums.value = medRes.items
  }
  catch (err) {
    errorMessage.value = extractErrorMessage(err, 'Could not load Social Media Integrations.')
  }
  finally {
    loading.value = false
  }
}

async function handleOAuthCallbackIfPresent() {
  const isCallback = route.query.social_oauth_callback === '1'
  const state = typeof route.query.state === 'string' ? route.query.state : ''
  const code = typeof route.query.code === 'string' ? route.query.code : ''
  const oauthError = typeof route.query.error === 'string' ? route.query.error : ''
  const oauthErrDesc = typeof route.query.error_description === 'string' ? route.query.error_description : ''
  if (!isCallback && (!state || route.query.oauth_callback === '1')) {
    return
  }
  if (!state && !oauthError) {
    return
  }
  try {
    const conn = await request<SocialOAuthConnectionItem>(
      '/api/v1/social-integrations/oauth/complete',
      {
        method: 'POST',
        body: {
          state,
          code: code || null,
          error: oauthError || null,
          error_description: oauthErrDesc || null,
        },
      },
    )
    toast.add({
      title: 'Facebook account connected',
      description: `${conn.account_name}: discovered ${conn.business_count} business(es) and ${conn.discovered_accounts_count} Page(s).`,
      color: 'success',
    })
  }
  catch (err) {
    toast.add({
      title: 'Facebook OAuth failed',
      description: extractErrorMessage(err, 'Could not complete Facebook authorization.'),
      color: 'error',
    })
  }
  finally {
    await router.replace({ path: '/settings', hash: '#social-media-integrations', query: {} })
    await loadOverview()
  }
}

async function saveFacebookApp() {
  if (!appForm.value.app_id.trim() && !appForm.value.app_secret.trim()) return
  savingAppCreds.value = true
  try {
    const status = await request('/api/v1/social-integrations/facebook/app', {
      method: 'PUT',
      body: {
        app_id: appForm.value.app_id.trim() || null,
        app_secret: appForm.value.app_secret.trim() || null,
      },
    })
    if (overview.value) {
      overview.value.facebook_app = status as SocialIntegrationsOverview['facebook_app']
    }
    appForm.value = { app_id: '', app_secret: '' }
    toast.add({
      title: 'Meta App credentials saved',
      description: 'Encrypted with Fernet and ready for Facebook OAuth connections.',
      color: 'success',
    })
  }
  catch (err) {
    toast.add({
      title: 'Could not save Meta App credentials',
      description: extractErrorMessage(err, 'Check App ID and App Secret.'),
      color: 'error',
    })
  }
  finally {
    savingAppCreds.value = false
  }
}

function openConnectModal(reconnect: SocialOAuthConnectionItem | null = null) {
  reconnectingConn.value = reconnect
  const origin = import.meta.client ? window.location.origin : ''
  const defaultRedirect = origin
    ? `${origin}/settings?social_oauth_callback=1`
    : overview.value?.facebook_app.default_redirect_uri || ''
  oauthForm.value = {
    app_id: '',
    app_secret: '',
    redirect_uri: defaultRedirect,
    include_business_pages: reconnect ? reconnect.include_business_pages : true,
  }
  oauthModalOpen.value = true
}

async function startFacebookOAuth() {
  startingOauth.value = true
  try {
    const res = await request<{ authorization_url: string; state: string }>(
      '/api/v1/social-integrations/oauth/start',
      {
        method: 'POST',
        body: {
          platform_key: 'facebook',
          redirect_uri: oauthForm.value.redirect_uri.trim() || null,
          app_id: oauthForm.value.app_id.trim() || null,
          app_secret: oauthForm.value.app_secret.trim() || null,
          include_business_pages: oauthForm.value.include_business_pages,
          reconnect_connection_id: reconnectingConn.value?.id ?? null,
        },
      },
    )
    oauthModalOpen.value = false
    if (import.meta.client) {
      window.location.assign(res.authorization_url)
    }
  }
  catch (err) {
    toast.add({
      title: 'Could not start Facebook OAuth',
      description: extractErrorMessage(err, 'Configure Meta App ID & App Secret first.'),
      color: 'error',
    })
  }
  finally {
    startingOauth.value = false
  }
}

async function refreshConnection(conn: SocialOAuthConnectionItem) {
  busyConnectionId.value = conn.id
  try {
    const updated = await request<SocialOAuthConnectionItem>(
      `/api/v1/social-integrations/oauth-connections/${conn.id}/refresh`,
      { method: 'POST' },
    )
    toast.add({
      title: 'Businesses & Pages refreshed',
      description: `${updated.account_name}: ${updated.business_count} business(es), ${updated.discovered_accounts_count} Page(s) (${updated.publishing_permitted_count} publishing permitted).`,
      color: 'success',
    })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Refresh failed',
      description: extractErrorMessage(err, 'Could not refresh Meta Businesses and Pages.'),
      color: 'error',
    })
    await loadOverview()
  }
  finally {
    busyConnectionId.value = null
  }
}

async function testConnection(conn: SocialOAuthConnectionItem) {
  busyConnectionId.value = conn.id
  try {
    const updated = await request<SocialOAuthConnectionItem>(
      `/api/v1/social-integrations/oauth-connections/${conn.id}/test`,
      { method: 'POST' },
    )
    toast.add({
      title: updated.status === 'connected' ? 'Connection healthy' : `Status: ${getSocialAccountStatusBadge(updated.status).label}`,
      description: updated.last_error_message || `Verified ${updated.account_name} (${updated.granted_permissions.length} permission(s)).`,
      color: updated.status === 'connected' ? 'success' : 'warning',
    })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Connection test failed',
      description: extractErrorMessage(err, 'Verify authorization and permissions.'),
      color: 'error',
    })
  }
  finally {
    busyConnectionId.value = null
  }
}

async function confirmDisconnect() {
  if (!disconnectTarget.value) return
  disconnecting.value = true
  try {
    const conn = disconnectTarget.value
    await request(`/api/v1/social-integrations/oauth-connections/${conn.id}/disconnect`, {
      method: 'POST',
    })
    toast.add({
      title: 'Facebook account disconnected',
      description: `Disconnected ${conn.account_name}. Website assignments, failover authorizations, and publication history were preserved.`,
      color: 'neutral',
    })
    disconnectTarget.value = null
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Disconnect failed',
      description: extractErrorMessage(err, 'Could not disconnect OAuth account.'),
      color: 'error',
    })
  }
  finally {
    disconnecting.value = false
  }
}

async function toggleAccountActive(acc: SocialPublishingAccountItem, nextActive: boolean) {
  busyAccountId.value = acc.id
  try {
    await request(`/api/v1/social-integrations/accounts/${acc.id}`, {
      method: 'PATCH',
      body: { is_active: nextActive },
    })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Could not update account status',
      description: extractErrorMessage(err, 'Try again.'),
      color: 'error',
    })
  }
  finally {
    busyAccountId.value = null
  }
}

async function changeAccountMedium(acc: SocialPublishingAccountItem, mediumId: number) {
  busyAccountId.value = acc.id
  try {
    await request(`/api/v1/social-integrations/accounts/${acc.id}`, {
      method: 'PATCH',
      body: mediumId > 0 ? { medium_id: mediumId } : { clear_medium_id: true },
    })
    toast.add({ title: 'Medium assignment updated', color: 'success' })
    await loadOverview()
  }
  catch (err) {
    toast.add({
      title: 'Could not update Medium',
      description: extractErrorMessage(err, 'Ensure the Medium matches this platform.'),
      color: 'error',
    })
  }
  finally {
    busyAccountId.value = null
  }
}

async function copyRedirectUri() {
  const uri = import.meta.client
    ? `${window.location.origin}/settings?social_oauth_callback=1`
    : overview.value?.facebook_app.default_redirect_uri || ''
  if (!uri || !import.meta.client) return
  try {
    await navigator.clipboard.writeText(uri)
    toast.add({ title: 'Redirect URI copied', color: 'success' })
  }
  catch {
    toast.add({ title: 'Copy failed', color: 'warning' })
  }
}

onMounted(async () => {
  await handleOAuthCallbackIfPresent()
  await loadOverview()
})
</script>

<template>
  <section
    id="social-media-integrations"
    class="scroll-mt-4 rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900"
  >
    <div class="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-4 dark:border-slate-800">
      <div>
        <h2 class="text-base font-semibold text-slate-900 dark:text-slate-100">
          Social Media Integrations
        </h2>
        <p class="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
          Authorize Facebook user accounts once to discover all Meta Business Portfolios and Pages centrally. Connect discovered Pages to websites inside
          <strong>Websites → Select Website → Social Profiles → Connect Accounts</strong>.
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <UButton
          color="neutral"
          variant="outline"
          size="xs"
          :loading="loading"
          @click="loadOverview"
        >
          <RefreshCw class="mr-1 h-3.5 w-3.5" />
          Reload
        </UButton>
        <UButton
          color="primary"
          size="xs"
          @click="openConnectModal(null)"
        >
          <Plus class="mr-1 h-3.5 w-3.5" />
          {{ activeFacebookCount > 0 ? 'Connect Additional Account' : 'Connect Facebook Account' }}
        </UButton>
      </div>
    </div>

    <div class="space-y-6 p-5 text-xs">
      <AppErrorState
        v-if="errorMessage && !loading"
        title="Social Media Integrations unavailable"
        :message="errorMessage"
        retryable
        @retry="loadOverview"
      />

      <div v-else-if="loading" class="space-y-3">
        <USkeleton class="h-24 w-full" />
        <USkeleton class="h-40 w-full" />
      </div>

      <template v-else-if="overview">
        <!-- Meta App Configuration -->
        <div class="rounded-lg border border-slate-200 bg-slate-50/70 p-4 dark:border-slate-800 dark:bg-slate-950/40">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div>
              <div class="flex items-center gap-2">
                <KeyRound class="h-4 w-4 text-primary" />
                <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
                  Meta / Facebook OAuth App Credentials
                </h3>
                <UBadge
                  :color="overview.facebook_app.app_id_configured && overview.facebook_app.app_secret_configured ? 'success' : 'warning'"
                  variant="subtle"
                  size="xs"
                >
                  {{ overview.facebook_app.app_id_configured && overview.facebook_app.app_secret_configured ? 'Configured (Encrypted)' : 'Setup Required' }}
                </UBadge>
              </div>
              <p class="mt-1 text-xs text-slate-500 dark:text-slate-400">
                Saved once and encrypted with Fernet. Reused automatically when connecting additional Facebook accounts.
              </p>
              <div class="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                <span>OAuth Redirect URI:</span>
                <code class="rounded bg-white px-2 py-0.5 font-mono text-slate-700 dark:bg-slate-900 dark:text-slate-300">
                  {{ overview.facebook_app.default_redirect_uri }}
                </code>
                <UButton size="xs" color="neutral" variant="ghost" @click="copyRedirectUri">
                  <Copy class="h-3 w-3" />
                </UButton>
              </div>
            </div>
            <div class="flex flex-wrap items-end gap-2">
              <div class="w-44">
                <label class="mb-1 block text-[11px] font-medium text-slate-600 dark:text-slate-300">
                  App ID {{ overview.facebook_app.app_id_masked ? `(${overview.facebook_app.app_id_masked})` : '' }}
                </label>
                <UInput
                  v-model="appForm.app_id"
                  size="xs"
                  :placeholder="overview.facebook_app.app_id_configured ? 'Leave blank to keep stored' : 'Meta App ID'"
                />
              </div>
              <div class="w-48">
                <label class="mb-1 block text-[11px] font-medium text-slate-600 dark:text-slate-300">
                  App Secret {{ overview.facebook_app.app_secret_masked ? `(${overview.facebook_app.app_secret_masked})` : '' }}
                </label>
                <UInput
                  v-model="appForm.app_secret"
                  type="password"
                  size="xs"
                  autocomplete="new-password"
                  :placeholder="overview.facebook_app.app_secret_configured ? 'Leave blank to keep stored' : 'Meta App Secret'"
                />
              </div>
              <UButton
                size="xs"
                color="neutral"
                variant="outline"
                :loading="savingAppCreds"
                :disabled="!appForm.app_id.trim() && !appForm.app_secret.trim()"
                @click="saveFacebookApp"
              >
                Save App Credentials
              </UButton>
            </div>
          </div>
        </div>

        <!-- Connected Facebook User OAuth Accounts -->
        <div class="space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Connected Facebook Accounts ({{ facebookConnections.length }})
            </h3>
            <span class="text-[11px] text-slate-500">
              Multiple Facebook user accounts can be connected simultaneously without overwriting existing tokens.
            </span>
          </div>

          <AppEmptyState
            v-if="facebookConnections.length === 0"
            title="No Facebook accounts connected yet"
            description="Click 'Connect Facebook Account' above to authorize your first Facebook account and discover all managed Pages and Meta Business Portfolios."
          />

          <div v-else class="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div
              v-for="conn in facebookConnections"
              :key="conn.id"
              class="space-y-3 rounded-lg border border-slate-200 p-4 dark:border-slate-800"
            >
              <div class="flex items-start justify-between gap-3">
                <div class="flex min-w-0 items-center gap-2.5">
                  <img
                    v-if="conn.profile_image_url"
                    :src="conn.profile_image_url"
                    :alt="conn.account_name"
                    class="h-9 w-9 shrink-0 rounded-full border border-slate-200 object-cover dark:border-slate-700"
                  >
                  <div class="min-w-0">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span class="truncate text-sm font-semibold text-slate-900 dark:text-slate-100">
                        {{ conn.account_name }}
                      </span>
                      <UBadge
                        :color="getSocialAccountStatusBadge(conn.status).color"
                        variant="subtle"
                        size="xs"
                      >
                        {{ getSocialAccountStatusBadge(conn.status).label }}
                      </UBadge>
                    </div>
                    <p class="truncate font-mono text-[11px] text-slate-500">
                      ID: {{ conn.external_user_id }}{{ conn.account_email ? ` · ${conn.account_email}` : '' }}
                    </p>
                  </div>
                </div>
                <span v-if="conn.api_version" class="shrink-0 font-mono text-[10px] text-slate-400">
                  Graph {{ conn.api_version }}
                </span>
              </div>

              <div class="grid grid-cols-3 gap-2 rounded-md bg-slate-50 p-2.5 text-[11px] dark:bg-slate-950/60">
                <div>
                  <span class="block text-slate-400">Businesses</span>
                  <span class="font-semibold text-slate-800 dark:text-slate-200">{{ conn.business_count }}</span>
                </div>
                <div>
                  <span class="block text-slate-400">Discovered Pages</span>
                  <span class="font-semibold text-slate-800 dark:text-slate-200">
                    {{ conn.discovered_accounts_count }} ({{ conn.publishing_permitted_count }} ready)
                  </span>
                </div>
                <div>
                  <span class="block text-slate-400">Token Expires</span>
                  <span class="font-mono text-slate-700 dark:text-slate-300">
                    {{ conn.token_expires_at ? formatDateTime(conn.token_expires_at) : 'Unknown / Long-lived' }}
                  </span>
                </div>
              </div>

              <div class="space-y-1.5">
                <div v-if="conn.granted_permissions.length" class="flex flex-wrap items-center gap-1">
                  <span class="text-[11px] text-slate-500">Granted:</span>
                  <UBadge
                    v-for="perm in conn.granted_permissions"
                    :key="perm"
                    color="success"
                    variant="soft"
                    size="xs"
                  >
                    {{ perm }}
                  </UBadge>
                </div>
                <div v-if="conn.missing_permissions.length" class="flex flex-wrap items-center gap-1">
                  <span class="text-[11px] text-amber-600 dark:text-amber-400">Missing:</span>
                  <UBadge
                    v-for="perm in conn.missing_permissions"
                    :key="perm"
                    color="warning"
                    variant="soft"
                    size="xs"
                  >
                    {{ perm }}
                  </UBadge>
                </div>
                <p v-if="conn.last_error_message" class="text-[11px] text-rose-600 dark:text-rose-400">
                  {{ conn.last_error_message }}
                </p>
                <p v-if="conn.migration_review_required && conn.migration_note" class="text-[11px] text-amber-600 dark:text-amber-400">
                  Migration review: {{ conn.migration_note }}
                </p>
                <p v-for="w in conn.warnings" :key="w" class="text-[11px] text-amber-600 dark:text-amber-400">
                  {{ w }}
                </p>
              </div>

              <div class="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2.5 dark:border-slate-800">
                <span class="text-[11px] text-slate-400">
                  Last synced: {{ conn.last_synced_at ? formatDateTime(conn.last_synced_at) : 'Never' }}
                </span>
                <div class="flex flex-wrap gap-1.5">
                  <UButton
                    size="xs"
                    color="neutral"
                    variant="outline"
                    :loading="busyConnectionId === conn.id"
                    :disabled="conn.status === 'disconnected'"
                    @click="refreshConnection(conn)"
                  >
                    <RefreshCw class="mr-1 h-3 w-3" />
                    Refresh Businesses and Pages
                  </UButton>
                  <UButton
                    size="xs"
                    color="neutral"
                    variant="outline"
                    :loading="busyConnectionId === conn.id"
                    :disabled="conn.status === 'disconnected'"
                    @click="testConnection(conn)"
                  >
                    <CheckCircle2 class="mr-1 h-3 w-3" />
                    Test Connection
                  </UButton>
                  <UButton
                    size="xs"
                    color="primary"
                    variant="soft"
                    @click="openConnectModal(conn)"
                  >
                    <ShieldCheck class="mr-1 h-3 w-3" />
                    Reconnect Account
                  </UButton>
                  <UButton
                    v-if="conn.status !== 'disconnected'"
                    size="xs"
                    color="error"
                    variant="ghost"
                    @click="disconnectTarget = conn"
                  >
                    <Unplug class="mr-1 h-3 w-3" />
                    Disconnect Account
                  </UButton>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- Discovered Meta Business Portfolios -->
        <div v-if="overview.businesses.length" class="space-y-2">
          <h3 class="flex items-center gap-1.5 text-sm font-semibold text-slate-900 dark:text-slate-100">
            <Building2 class="h-4 w-4 text-slate-500" />
            Discovered Meta Business Portfolios ({{ overview.businesses.length }})
          </h3>
          <div class="flex flex-wrap gap-2">
            <div
              v-for="biz in overview.businesses"
              :key="biz.id"
              class="rounded-md border border-slate-200 bg-slate-50 px-3 py-1.5 dark:border-slate-800 dark:bg-slate-950/60"
            >
              <span class="font-medium text-slate-900 dark:text-slate-100">{{ biz.name }}</span>
              <span class="ml-1.5 font-mono text-[10px] text-slate-400">{{ biz.external_business_id }}</span>
              <UBadge class="ml-2" size="xs" color="neutral" variant="subtle">
                {{ biz.page_count }} Page{{ biz.page_count === 1 ? '' : 's' }}
              </UBadge>
            </div>
          </div>
        </div>

        <!-- Centralized Social Account Registry -->
        <div class="space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
                Centralized Social Account Registry ({{ overview.publishing_accounts.length }})
              </h3>
              <p class="text-[11px] text-slate-500">
                Each Facebook Page is deduplicated by external Page ID. Enable/disable accounts or pick their Social Medium here; connect them to websites in each website's Social Profiles tab.
              </p>
            </div>
            <div class="flex items-center gap-2">
              <UInput
                v-model="accountSearch"
                size="xs"
                placeholder="Search Page, Business, or OAuth account…"
                class="w-60"
              />
            </div>
          </div>

          <AppEmptyState
            v-if="filteredAccounts.length === 0"
            title="No discovered social publishing accounts yet"
            description="Connect a Facebook account and refresh Businesses and Pages to populate the centralized account registry."
          />

          <div v-else class="overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-800">
            <table class="min-w-full divide-y divide-slate-200 text-left text-xs dark:divide-slate-800">
              <thead class="bg-slate-50 text-slate-500 dark:bg-slate-950/60 dark:text-slate-400">
                <tr>
                  <th class="px-4 py-2.5 font-medium">Page / Account</th>
                  <th class="px-3 py-2.5 font-medium">Business Portfolio</th>
                  <th class="px-3 py-2.5 font-medium">OAuth Authorizations</th>
                  <th class="px-3 py-2.5 font-medium">Assigned Medium</th>
                  <th class="px-3 py-2.5 font-medium">Status</th>
                  <th class="px-3 py-2.5 font-medium">Connected Websites</th>
                  <th class="px-4 py-2.5 text-right font-medium">Enabled</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-slate-100 dark:divide-slate-800/80">
                <tr
                  v-for="acc in filteredAccounts"
                  :key="acc.id"
                  class="hover:bg-slate-50/70 dark:hover:bg-slate-800/40"
                >
                  <td class="px-4 py-3">
                    <div class="flex items-center gap-2">
                      <img
                        v-if="acc.profile_image_url"
                        :src="acc.profile_image_url"
                        :alt="acc.account_name"
                        class="h-7 w-7 shrink-0 rounded-full border border-slate-200 object-cover dark:border-slate-700"
                      >
                      <div class="min-w-0">
                        <div class="flex items-center gap-1.5">
                          <span class="font-medium text-slate-900 dark:text-slate-100">{{ acc.account_name }}</span>
                          <UBadge size="xs" color="neutral" variant="subtle">{{ acc.platform_display_name }}</UBadge>
                          <a
                            v-if="acc.profile_url"
                            :href="acc.profile_url"
                            target="_blank"
                            rel="noopener noreferrer"
                            class="text-slate-400 hover:text-primary"
                          >
                            <ExternalLink class="h-3 w-3" />
                          </a>
                        </div>
                        <p class="font-mono text-[10px] text-slate-400">
                          ID: {{ acc.external_account_id }}{{ acc.category ? ` · ${acc.category}` : '' }}
                        </p>
                      </div>
                    </div>
                  </td>
                  <td class="px-3 py-3 text-slate-600 dark:text-slate-300">
                    <template v-if="acc.business_associations.length">
                      <div v-for="b in acc.business_associations" :key="b.external_business_id || b.name" class="text-[11px]">
                        {{ b.name }}
                      </div>
                    </template>
                    <span v-else class="text-slate-400">Direct / Personal</span>
                  </td>
                  <td class="px-3 py-3">
                    <div class="space-y-1">
                      <div
                        v-for="auth in acc.authorizations"
                        :key="auth.id"
                        class="flex flex-wrap items-center gap-1 text-[11px]"
                      >
                        <span class="font-medium text-slate-700 dark:text-slate-200">{{ auth.oauth_account_name }}</span>
                        <UBadge
                          :color="getSocialAccountStatusBadge(auth.status).color"
                          variant="soft"
                          size="xs"
                        >
                          {{ auth.relationship_type.replace('_', ' ') }}
                        </UBadge>
                      </div>
                    </div>
                  </td>
                  <td class="px-3 py-3">
                    <USelect
                      :model-value="acc.medium_id ?? 0"
                      :items="mediumOptionsFor(acc.platform_key)"
                      value-key="value"
                      size="xs"
                      class="w-44"
                      :disabled="busyAccountId === acc.id"
                      @update:model-value="changeAccountMedium(acc, Number($event))"
                    />
                    <p class="mt-1 text-[10px] text-slate-400">
                      Backlink: {{ acc.backlink_frequency_label }} · Random: {{ acc.random_frequency_label }}
                    </p>
                  </td>
                  <td class="px-3 py-3">
                    <UBadge
                      :color="getSocialAccountStatusBadge(acc.status).color"
                      variant="subtle"
                      size="xs"
                    >
                      {{ acc.publishing_readiness_label }}
                    </UBadge>
                  </td>
                  <td class="px-3 py-3">
                    <div v-if="acc.assigned_websites.length" class="flex flex-wrap gap-1">
                      <UBadge
                        v-for="site in acc.assigned_websites"
                        :key="site.website_id"
                        color="info"
                        variant="soft"
                        size="xs"
                      >
                        <Link2 class="mr-1 h-2.5 w-2.5" />
                        {{ site.website_name }}
                      </UBadge>
                    </div>
                    <span v-else class="text-slate-400">Not connected to any website</span>
                  </td>
                  <td class="px-4 py-3 text-right">
                    <USwitch
                      :model-value="acc.is_active"
                      :disabled="busyAccountId === acc.id"
                      @update:model-value="toggleAccountActive(acc, Boolean($event))"
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- Future Social Media Integrations Architecture Preview -->
        <div class="space-y-2 border-t border-slate-100 pt-4 dark:border-slate-800">
          <h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100">
            Future Social Media Integrations
          </h3>
          <p class="text-[11px] text-slate-500">
            These providers follow the same centralized authorization → account registry → Websites &gt; Social Profiles &gt; Connect Accounts pattern and will be enabled once implemented and tested.
          </p>
          <div class="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
            <div
              v-for="prov in futureProviders"
              :key="prov.platform_key"
              class="rounded-md border border-dashed border-slate-200 p-3 dark:border-slate-800"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="font-medium text-slate-800 dark:text-slate-200">{{ prov.display_name }}</span>
                <UBadge color="neutral" variant="subtle" size="xs">Not yet implemented</UBadge>
              </div>
              <p class="mt-1 font-mono text-[10px] text-slate-400">Auth: {{ prov.auth_method }}</p>
              <p class="mt-1 text-[11px] text-slate-500">{{ prov.notes }}</p>
            </div>
          </div>
        </div>
      </template>
    </div>

    <!-- Connect / Reconnect Facebook Account Modal -->
    <UModal
      v-model:open="oauthModalOpen"
      :title="reconnectingConn ? `Reconnect ${reconnectingConn.account_name}` : (activeFacebookCount > 0 ? 'Connect Additional Facebook Account' : 'Connect Facebook Account')"
    >
      <template #body>
        <form class="space-y-4 text-xs" @submit.prevent="startFacebookOAuth">
          <p class="text-slate-500 dark:text-slate-400">
            Meta will ask you to authorize your Facebook account, Business Portfolios, and Pages. Connecting another Facebook account preserves all previously connected accounts and credentials.
          </p>
          <div>
            <label class="mb-1 block font-medium text-slate-700 dark:text-slate-300">
              OAuth Redirect URI *
            </label>
            <UInput v-model="oauthForm.redirect_uri" required class="w-full" />
            <p class="mt-1 text-[11px] text-slate-400">
              Must match an Authorized Redirect URI in Meta Developers → Facebook Login Settings.
            </p>
          </div>
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label class="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                Meta App ID (optional override)
              </label>
              <UInput
                v-model="oauthForm.app_id"
                :placeholder="overview?.facebook_app.app_id_configured ? 'Using stored App ID' : 'Enter Meta App ID'"
                class="w-full"
              />
            </div>
            <div>
              <label class="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                Meta App Secret (optional override)
              </label>
              <UInput
                v-model="oauthForm.app_secret"
                type="password"
                autocomplete="new-password"
                :placeholder="overview?.facebook_app.app_secret_configured ? 'Using stored App Secret' : 'Enter Meta App Secret'"
                class="w-full"
              />
            </div>
          </div>
          <label class="flex items-start gap-2 rounded-md border border-slate-200 p-3 dark:border-slate-800">
            <USwitch v-model="oauthForm.include_business_pages" />
            <div>
              <span class="block font-medium text-slate-800 dark:text-slate-200">
                Discover Meta Business Portfolios (owned_pages &amp; client_pages)
              </span>
              <span class="text-[11px] text-slate-500">
                Requests <code>business_management</code> along with <code>pages_show_list</code>, <code>pages_read_engagement</code>, and <code>pages_manage_posts</code>.
              </span>
            </div>
          </label>
          <div class="flex justify-end gap-2 pt-2">
            <UButton color="neutral" variant="outline" size="sm" @click="oauthModalOpen = false">
              Cancel
            </UButton>
            <UButton type="submit" color="primary" size="sm" :loading="startingOauth">
              Continue to Facebook OAuth
            </UButton>
          </div>
        </form>
      </template>
    </UModal>

    <AppConfirmDialog
      :open="Boolean(disconnectTarget)"
      title="Disconnect Facebook OAuth account?"
      :description="disconnectTarget ? `Disconnect '${disconnectTarget.account_name}' and clear its stored OAuth tokens? If another connected Facebook account still authorizes a Page, that Page remains publishing-ready. Website assignments and publication history are preserved.` : ''"
      confirm-label="Disconnect Account"
      confirm-color="error"
      :loading="disconnecting"
      @confirm="confirmDisconnect"
      @update:open="(val) => { if (!val) disconnectTarget = null }"
    />
  </section>
</template>
