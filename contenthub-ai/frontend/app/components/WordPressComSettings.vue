<script setup lang="ts">
import { Copy, ExternalLink, RefreshCw, Save, Unplug } from 'lucide-vue-next'
import type { Medium } from '~/types/mediums'
import type {
  WordPressComConnection,
  WordPressComPost,
  WordPressTaxonomyTerm,
} from '~/types/wordpressCom'
import { extractErrorMessage, formatDateTime, manilaDateTimeToUtc } from '~/utils/format'

const props = defineProps<{
  medium: Medium | null
  websites: { id: number; name: string }[]
}>()

const clientId = defineModel<string>('clientId', { default: '' })
const clientSecret = defineModel<string>('clientSecret', { default: '' })
const timezone = defineModel<string>('timezone', { default: 'Asia/Manila' })

const api = useWordPressComApi()
const toast = useToast()
const connection = ref<WordPressComConnection | null>(null)
const fallbackRedirectUrl = ref('')
const categories = ref<WordPressTaxonomyTerm[]>([])
const tags = ref<WordPressTaxonomyTerm[]>([])
const scheduledPosts = ref<WordPressComPost[]>([])
const rescheduleTimes = ref<Record<number, string>>({})
const selectedCategories = ref<string[]>([])
const selectedTags = ref<string[]>([])
const websiteId = ref<number | undefined>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')

const assignedWebsites = computed(() => {
  const assigned = new Set(props.medium?.assigned_website_ids ?? [])
  return props.websites.filter(site => assigned.has(site.id))
})
const connected = computed(() => connection.value?.connected === true)
const hasClientSecret = computed(() =>
  connection.value !== null
    ? Boolean(connection.value.has_client_secret)
    : Boolean(props.medium?.wordpress_com?.has_client_secret),
)
const credentialWarning = computed(() =>
  connection.value !== null
    ? (connection.value.credential_warning ?? '')
    : (props.medium?.wordpress_com?.credential_warning ?? ''),
)
const credentialsUnreadable = computed(() =>
  connection.value !== null
    ? Boolean(connection.value.credentials_unreadable)
    : Boolean(props.medium?.wordpress_com?.credentials_unreadable),
)
const redirectUrl = computed(() =>
  connection.value?.redirect_url
  || fallbackRedirectUrl.value
  || (typeof window !== 'undefined'
    ? `${window.location.origin}/api/v1/editorial/wordpress-com/callback`
    : '/api/v1/editorial/wordpress-com/callback'),
)

async function loadGlobalConfig() {
  try {
    const cfg = await api.config()
    fallbackRedirectUrl.value = cfg.redirect_url
    if (!timezone.value) timezone.value = cfg.default_timezone || 'Asia/Manila'
  }
  catch {
    // Keep window.location.origin fallback if config endpoint is momentarily unreachable.
  }
}

async function copyRedirectUrl() {
  try {
    await navigator.clipboard.writeText(redirectUrl.value)
    toast.add({ title: 'OAuth redirect URL copied', color: 'success' })
  }
  catch (err) {
    toast.add({
      title: 'Copy failed',
      description: extractErrorMessage(err, 'Could not copy the redirect URL.'),
      color: 'error',
    })
  }
}

async function loadConnection(mediumId: number) {
  loading.value = true
  error.value = ''
  categories.value = []
  tags.value = []
  scheduledPosts.value = []
  try {
    connection.value = await api.status(mediumId)
    if (!clientId.value && connection.value.client_id) {
      clientId.value = connection.value.client_id
    }
    if (connection.value.timezone) {
      timezone.value = connection.value.timezone
    }
    selectedCategories.value = (connection.value.default_categories ?? []).map(String)
    selectedTags.value = (connection.value.default_tags ?? []).map(String)
    if (connected.value) {
      const [categoryItems, tagItems, futurePosts] = await Promise.all([
        api.taxonomy(mediumId, 'categories'),
        api.taxonomy(mediumId, 'tags'),
        api.posts(mediumId, 'future'),
      ])
      categories.value = categoryItems
      tags.value = tagItems
      scheduledPosts.value = futurePosts
    }
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not load WordPress.com connection.')
  }
  finally {
    loading.value = false
  }
}

async function saveAppSettings(silent = false): Promise<boolean> {
  if (!props.medium) return false
  saving.value = true
  error.value = ''
  try {
    connection.value = await api.saveSettings(props.medium.id, {
      client_id: clientId.value.trim(),
      ...(clientSecret.value.trim() ? { client_secret: clientSecret.value.trim() } : {}),
      timezone: timezone.value.trim() || 'Asia/Manila',
    })
    clientId.value = connection.value.client_id || clientId.value.trim()
    clientSecret.value = ''
    timezone.value = connection.value.timezone || 'Asia/Manila'
    if (!silent) {
      toast.add({ title: 'WordPress.com app settings saved', color: 'success' })
    }
    return true
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not save WordPress.com app settings.')
    return false
  }
  finally {
    saving.value = false
  }
}

async function refreshScheduledPosts() {
  if (!props.medium || saving.value) return
  saving.value = true
  error.value = ''
  try {
    scheduledPosts.value = await api.posts(props.medium.id, 'future')
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not refresh scheduled WordPress.com posts.')
  }
  finally {
    saving.value = false
  }
}

async function cancelScheduledPost(post: WordPressComPost) {
  if (!props.medium || saving.value) return
  saving.value = true
  error.value = ''
  try {
    await api.cancelPost(props.medium.id, post.id)
    scheduledPosts.value = scheduledPosts.value.filter(item => item.id !== post.id)
    toast.add({ title: 'WordPress.com post cancelled', color: 'success' })
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not cancel the scheduled WordPress.com post.')
  }
  finally {
    saving.value = false
  }
}

async function reschedulePost(post: WordPressComPost) {
  if (!props.medium || saving.value) return
  const scheduledAt = manilaDateTimeToUtc(rescheduleTimes.value[post.id] ?? '')
  if (!scheduledAt || Date.parse(scheduledAt) <= Date.now()) {
    error.value = 'Enter a valid future publication time in Asia/Manila.'
    return
  }
  saving.value = true
  error.value = ''
  try {
    await api.reschedulePost(props.medium.id, post.id, scheduledAt)
    scheduledPosts.value = await api.posts(props.medium.id, 'future')
    toast.add({ title: 'WordPress.com post rescheduled', color: 'success' })
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not reschedule the WordPress.com post.')
  }
  finally {
    saving.value = false
  }
}

function postTitle(post: WordPressComPost): string {
  return typeof post.title === 'string' ? post.title : post.title.rendered
}

function formatGmtDate(value: string | null): string {
  if (!value) return 'Never'
  const normalized = value.replace(' ', 'T')
  const withTimezone = /(?:Z|[+-]\d{2}:\d{2})$/i.test(normalized)
    ? normalized
    : `${normalized}Z`
  return formatDateTime(withTimezone, timezone.value || 'Asia/Manila')
}

async function connect() {
  if (!props.medium || !websiteId.value || saving.value) return
  const hasUnsavedAppFields = Boolean(
    clientSecret.value.trim()
    || clientId.value.trim() !== (connection.value?.client_id ?? '')
    || (timezone.value.trim() || 'Asia/Manila') !== (connection.value?.timezone ?? 'Asia/Manila'),
  )
  if (hasUnsavedAppFields) {
    const saved = await saveAppSettings(true)
    if (!saved) return
  }
  saving.value = true
  error.value = ''
  try {
    const result = await api.connect(props.medium.id, websiteId.value)
    window.location.assign(result.authorization_url)
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not start WordPress.com authorization.')
    saving.value = false
  }
}

async function testConnection() {
  if (!props.medium || saving.value) return
  saving.value = true
  error.value = ''
  try {
    connection.value = await api.test(props.medium.id)
    toast.add({ title: 'WordPress.com connection verified', color: 'success' })
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'WordPress.com connection test failed.')
  }
  finally {
    saving.value = false
  }
}

async function disconnect() {
  if (!props.medium || saving.value) return
  saving.value = true
  error.value = ''
  try {
    connection.value = await api.disconnect(props.medium.id)
    toast.add({ title: 'WordPress.com disconnected', color: 'success' })
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not disconnect WordPress.com.')
  }
  finally {
    saving.value = false
  }
}

async function saveDefaults() {
  if (!props.medium || saving.value) return
  saving.value = true
  error.value = ''
  try {
    connection.value = await api.saveDefaults(
      props.medium.id,
      selectedCategories.value.map(Number),
      selectedTags.value.map(Number),
    )
    toast.add({ title: 'WordPress.com defaults saved', color: 'success' })
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not save WordPress.com defaults.')
  }
  finally {
    saving.value = false
  }
}

watch(
  () => [props.medium?.id, props.medium?.assigned_website_ids] as const,
  () => {
    connection.value = null
    websiteId.value = assignedWebsites.value[0]?.id ?? props.websites[0]?.id
    if (props.medium) {
      void loadConnection(props.medium.id)
    }
    else {
      void loadGlobalConfig()
    }
  },
  { immediate: true },
)
</script>

<template>
  <fieldset class="space-y-3 rounded-lg border border-default bg-slate-50/50 p-3 dark:bg-slate-900/40">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <legend class="px-1 text-sm font-medium">WordPress.com REST API</legend>
      <UBadge
        v-if="connection"
        size="xs"
        variant="soft"
        :color="connected ? 'success' : connection.connection_status === 'error' ? 'error' : 'neutral'"
      >
        {{ connection.connection_status }}
      </UBadge>
    </div>
    <p class="text-xs text-muted">
      Configure this account's WordPress.com OAuth app credentials here (each WordPress.com medium can use its own app). Enter the WordPress.com website URL in Profile link above. Client Secret and OAuth tokens are encrypted at rest and never shown.
    </p>
    <UAlert v-if="credentialWarning" color="warning" variant="soft" :description="credentialWarning" />
    <UAlert v-if="error" color="error" variant="soft" :description="error" />

    <div class="grid gap-3 sm:grid-cols-2">
      <label class="space-y-1 text-xs">
        <span>Client ID</span>
        <UInput
          v-model="clientId"
          maxlength="200"
          placeholder="WordPress.com OAuth Client ID"
          class="w-full"
        />
      </label>
      <label class="space-y-1 text-xs">
        <span>{{ hasClientSecret ? 'Replace Client Secret (optional)' : 'Client Secret' }}</span>
        <UInput
          v-model="clientSecret"
          type="password"
          autocomplete="new-password"
          maxlength="4096"
          :placeholder="hasClientSecret ? 'Saved (leave blank to keep existing)' : 'WordPress.com OAuth Client Secret'"
          class="w-full"
        />
      </label>
      <label class="space-y-1 text-xs sm:col-span-2">
        <span>OAuth Redirect URL</span>
        <div class="flex gap-2">
          <UInput
            :model-value="redirectUrl"
            readonly
            class="w-full font-mono text-xs"
          />
          <UButton
            type="button"
            color="neutral"
            variant="outline"
            size="sm"
            aria-label="Copy OAuth redirect URL"
            @click="copyRedirectUrl"
          >
            <Copy class="size-4" />
          </UButton>
        </div>
        <span class="block text-[11px] text-muted">
          Register this exact callback URL in your WordPress.com developer application.
        </span>
      </label>
      <label class="space-y-1 text-xs sm:col-span-2">
        <span>Default Timezone</span>
        <UInput
          v-model="timezone"
          maxlength="64"
          placeholder="Asia/Manila"
          class="w-full"
        />
      </label>
    </div>

    <div v-if="!medium" class="text-xs text-muted">
      Click <strong>Save medium</strong> to store these app credentials, then open this medium to click <strong>Connect</strong>.
    </div>

    <template v-else>
      <div class="flex flex-wrap items-end gap-2">
        <UButton
          type="button"
          size="xs"
          color="neutral"
          variant="outline"
          :loading="saving"
          @click="saveAppSettings(false)"
        >
          <Save class="size-3.5" /> Save App Settings
        </UButton>
      </div>

      <div v-if="!connected" class="flex flex-wrap items-end gap-2 border-t border-default pt-3">
        <label class="min-w-52 flex-1 space-y-1 text-xs">
          <span>ContentHub website</span>
          <select
            v-model.number="websiteId"
            class="w-full rounded-md border border-default bg-default px-2 py-2 text-sm"
          >
            <option v-for="site in assignedWebsites" :key="site.id" :value="site.id">
              {{ site.name }}
            </option>
          </select>
        </label>
        <UButton
          type="button"
          size="sm"
          :loading="saving || loading"
          :disabled="!websiteId || !medium.profile_url || !clientId.trim() || (!hasClientSecret && !clientSecret.trim())"
          @click="connect"
        >
          <ExternalLink class="size-4" />
          {{ connection?.connection_status === 'error' || connection?.connection_status === 'disconnected' ? 'Reconnect' : 'Connect' }}
        </UButton>
      </div>

      <template v-if="connected">
        <div class="space-y-1 rounded-md border border-default p-2 text-xs">
          <p>Site: <a class="text-primary underline" :href="connection?.site_url ?? undefined" target="_blank" rel="noopener noreferrer">{{ connection?.site_url }}</a></p>
          <p>Site ID: <span class="font-mono">{{ connection?.site_id }}</span></p>
          <p>Granted scopes: {{ connection?.granted_scopes.join(', ') || 'Not reported by WordPress.com' }}</p>
          <p v-if="connection?.last_successful_publication">
            Last successful publication: {{ formatDateTime(connection.last_successful_publication, timezone || 'Asia/Manila') }}
          </p>
        </div>
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="space-y-1 text-xs">
            <span>Default categories</span>
            <select
              v-model="selectedCategories"
              multiple
              class="h-28 w-full rounded-md border border-default bg-default p-2 text-sm"
            >
              <option v-for="item in categories" :key="item.id" :value="String(item.id)">
                {{ item.name }}
              </option>
            </select>
          </label>
          <label class="space-y-1 text-xs">
            <span>Default tags</span>
            <select
              v-model="selectedTags"
              multiple
              class="h-28 w-full rounded-md border border-default bg-default p-2 text-sm"
            >
              <option v-for="item in tags" :key="item.id" :value="String(item.id)">
                {{ item.name }}
              </option>
            </select>
          </label>
        </div>
        <section class="space-y-2 rounded-md border border-default p-3">
          <div class="flex items-center justify-between gap-2">
            <h4 class="text-xs font-medium">Scheduled posts</h4>
            <UButton
              type="button"
              size="xs"
              color="neutral"
              variant="outline"
              :loading="saving"
              @click="refreshScheduledPosts"
            >
              Refresh
            </UButton>
          </div>
          <p v-if="!scheduledPosts.length" class="text-xs text-muted">No upcoming WordPress.com posts.</p>
          <ul v-else class="space-y-3">
            <li v-for="post in scheduledPosts" :key="post.id" class="space-y-2 border-t border-default pt-2">
              <p class="text-xs font-medium">{{ postTitle(post) }}</p>
              <p class="text-xs text-muted">Scheduled: {{ formatGmtDate(post.date_gmt) }}</p>
              <div class="flex flex-wrap items-end gap-2">
                <label class="min-w-52 flex-1 space-y-1 text-xs">
                  <span>New time (Asia/Manila)</span>
                  <input
                    v-model="rescheduleTimes[post.id]"
                    type="datetime-local"
                    step="60"
                    class="w-full rounded-md border border-default bg-default px-2 py-1.5"
                  >
                </label>
                <UButton
                  type="button"
                  size="xs"
                  color="neutral"
                  variant="outline"
                  :loading="saving"
                  @click="reschedulePost(post)"
                >
                  Reschedule
                </UButton>
                <UButton
                  type="button"
                  size="xs"
                  color="error"
                  variant="outline"
                  :loading="saving"
                  @click="cancelScheduledPost(post)"
                >
                  Cancel
                </UButton>
              </div>
            </li>
          </ul>
        </section>
      </template>

      <div class="flex flex-wrap gap-2">
        <UButton
          v-if="connected"
          type="button"
          color="neutral"
          variant="outline"
          size="xs"
          :loading="saving || loading"
          @click="connect"
        >
          <ExternalLink class="size-3.5" /> Reconnect
        </UButton>
        <UButton
          v-if="connected"
          type="button"
          color="neutral"
          variant="outline"
          size="xs"
          :loading="saving"
          @click="testConnection"
        >
          <RefreshCw class="size-3.5" /> Test Connection
        </UButton>
        <UButton
          v-if="connected"
          type="button"
          color="neutral"
          variant="outline"
          size="xs"
          :loading="saving"
          @click="saveDefaults"
        >
          Save Default Taxonomy
        </UButton>
        <UButton
          v-if="connected || credentialsUnreadable"
          type="button"
          color="error"
          variant="ghost"
          size="xs"
          :loading="saving"
          @click="disconnect"
        >
          <Unplug class="size-3.5" /> {{ credentialsUnreadable ? 'Reset Stored Credentials' : 'Disconnect' }}
        </UButton>
      </div>
    </template>
  </fieldset>
</template>
