<script setup lang="ts">
import type {
  Medium,
  MediumCategory,
  MediumInput,
  MediumPlatform,
  MediumPostType,
  TelegraphMediumConfig,
} from '~/types/mediums'
import type { WordPressComAppSettingsInput } from '~/types/wordpressCom'
import { extractErrorMessage } from '~/utils/format'
import {
  accountWeeklyTotal,
  buildAccountPostingLimitPayload,
  formatActivePostingLimit,
  mediumCategories,
  mediumPostTypes,
  postingFrequencies,
  publicHttpLink,
  readAccountPostingLimit,
  slugifyPlatformKey,
  type AccountPostingLimitSelection,
} from '~/utils/mediums'

const props = defineProps<{
  medium: Medium | null
  category: MediumCategory
  platforms: MediumPlatform[]
  websites: { id: number; name: string }[]
  existingSocialPlatformIds?: number[]
  saving: boolean
  error: string
  telegraphBusy?: boolean
}>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{
  save: [
    input: MediumInput,
    telegraph?: { config: TelegraphMediumConfig; createAccountIfMissing: boolean },
    wordpressCom?: WordPressComAppSettingsInput,
  ]
  platformCreated: [platform: MediumPlatform]
  telegraphAction: [action: 'create-account' | 'test', mediumId: number]
  close: []
}>()

const api = useMediumsApi()

const category = ref<MediumCategory>(props.category)
const platformId = ref<number | null>(null)
const accountName = ref('')
const profileUrl = ref('')
const notes = ref('')
const aiInstructions = ref('')
const articleMinWords = ref('')
const articleMaxWords = ref('')
const featuredImageEnabled = ref(true)
const enabled = ref(true)
const invalid = ref('')

const telegraphShortName = ref('')
const telegraphAuthorName = ref('')
const telegraphAuthorUrl = ref('')
const telegraphAccessToken = ref('')
const telegraphAutoCreateAccount = ref(true)
const telegraphAutoPublish = ref(false)

const wpClientId = ref('')
const wpClientSecret = ref('')
const wpTimezone = ref('Asia/Manila')

const addingPlatform = ref(false)
const newPlatformName = ref('')
const newPlatformKey = ref('')
const keyEdited = ref(false)
const platformSaving = ref(false)
const platformError = ref('')

const postTypeRows: { key: MediumPostType; label: string }[] = [
  { key: 'backlink_post', label: `${mediumPostTypes.backlink_post}s` },
  { key: 'random_post', label: `${mediumPostTypes.random_post}s` },
]
const limits = reactive<Record<MediumPostType, AccountPostingLimitSelection>>({
  backlink_post: readAccountPostingLimit(null, 'backlink_post'),
  random_post: readAccountPostingLimit(null, 'random_post'),
})

const availablePlatforms = computed(() =>
  props.platforms.filter(
    platform => platform.category === category.value && (platform.is_active || platform.id === props.medium?.platform_id),
  ),
)

const takenSocialPlatformIds = computed(() => new Set(props.existingSocialPlatformIds ?? []))

function isTakenSocialPlatform(id: number) {
  return category.value === 'social'
    && takenSocialPlatformIds.value.has(id)
    && id !== props.medium?.platform_id
}

const selectedPlatform = computed(() =>
  props.platforms.find(platform => platform.id === platformId.value) ?? null,
)

const isTelegraph = computed(() =>
  category.value === 'editorial' && selectedPlatform.value?.key === 'telegraph',
)
const isWordPressCom = computed(() =>
  category.value === 'editorial' && selectedPlatform.value?.key === 'wordpress_com',
)

watch(() => [open.value, props.medium] as const, ([visible, medium]) => {
  if (!visible) return
  category.value = medium?.category ?? props.category
  platformId.value = medium?.platform_id ?? null
  accountName.value = medium?.account_name ?? ''
  profileUrl.value = medium?.profile_url ?? ''
  notes.value = medium?.notes ?? ''
  aiInstructions.value = medium?.ai_instructions ?? ''
  articleMinWords.value = String(medium?.article_min_words ?? '')
  articleMaxWords.value = String(medium?.article_max_words ?? '')
  featuredImageEnabled.value = medium?.featured_image_enabled ?? true
  enabled.value = medium?.is_active ?? true
  limits.backlink_post = readAccountPostingLimit(medium, 'backlink_post')
  limits.random_post = readAccountPostingLimit(medium, 'random_post')
  telegraphShortName.value = medium?.telegraph?.short_name ?? ''
  telegraphAuthorName.value = medium?.telegraph?.author_name ?? ''
  telegraphAuthorUrl.value = medium?.telegraph?.author_url ?? ''
  telegraphAccessToken.value = ''
  telegraphAutoCreateAccount.value = !medium?.telegraph?.has_credentials
  telegraphAutoPublish.value = medium?.telegraph?.auto_publish_enabled ?? false
  wpClientId.value = medium?.wordpress_com?.client_id ?? ''
  wpClientSecret.value = ''
  wpTimezone.value = medium?.wordpress_com?.timezone ?? 'Asia/Manila'
  invalid.value = ''
  addingPlatform.value = false
  newPlatformName.value = ''
  newPlatformKey.value = ''
  keyEdited.value = false
  platformError.value = ''
}, { immediate: true })

function closeEditor() {
  open.value = false
  emit('close')
}

function handleOpenChange(value: boolean) {
  open.value = value
  if (!value) emit('close')
}

watch(category, () => {
  if (!availablePlatforms.value.some(platform => platform.id === platformId.value)) {
    platformId.value = null
  }
  addingPlatform.value = false
  platformError.value = ''
})

watch(newPlatformName, (name) => {
  if (!keyEdited.value) {
    newPlatformKey.value = slugifyPlatformKey(name)
  }
})

async function createInlinePlatform() {
  const name = newPlatformName.value.trim()
  const key = (newPlatformKey.value.trim() || slugifyPlatformKey(name)).trim()
  if (!name) {
    platformError.value = 'Enter a platform name.'
    return
  }
  if (!/^[a-z0-9_]+$/.test(key)) {
    platformError.value = 'Platform key must use lowercase letters, numbers, and underscores.'
    return
  }
  platformSaving.value = true
  platformError.value = ''
  try {
    const created = await api.createPlatform({
      category: category.value,
      key,
      name,
      is_active: true,
    })
    emit('platformCreated', created)
    platformId.value = created.id
    addingPlatform.value = false
    newPlatformName.value = ''
    newPlatformKey.value = ''
    keyEdited.value = false
  }
  catch (err) {
    platformError.value = extractErrorMessage(err, 'Could not add platform.')
  }
  finally {
    platformSaving.value = false
  }
}

function submit() {
  invalid.value = ''
  if (!accountName.value.trim() || platformId.value === null) {
    invalid.value = 'Enter an account name and select a platform.'
    return
  }
  if (profileUrl.value.trim() && !publicHttpLink(profileUrl.value.trim())) {
    invalid.value = 'Enter a valid HTTP or HTTPS profile link.'
    return
  }
  if (isTelegraph.value && telegraphAuthorUrl.value.trim() && !publicHttpLink(telegraphAuthorUrl.value.trim())?.startsWith('https://')) {
    invalid.value = 'Telegraph Author URL must use HTTPS.'
    return
  }
  const minimum = articleMinWords.value === '' ? null : Number(articleMinWords.value)
  const maximum = articleMaxWords.value === '' ? null : Number(articleMaxWords.value)
  if (category.value === 'editorial') {
    if ((minimum === null) !== (maximum === null)) {
      invalid.value = 'Enter both article length limits or leave both blank.'
      return
    }
    if (minimum !== null && maximum !== null && minimum > maximum) {
      invalid.value = 'Minimum article length must not exceed the maximum.'
      return
    }
  }
  const articleLengthChanged = category.value === 'editorial'
    && (minimum !== (props.medium?.article_min_words ?? null) || maximum !== (props.medium?.article_max_words ?? null))
  const hasToken = Boolean(props.medium?.telegraph?.has_credentials || telegraphAccessToken.value.trim())
  const shouldAutoCreate = isTelegraph.value && !telegraphAccessToken.value.trim() && telegraphAutoCreateAccount.value && !props.medium?.telegraph?.has_credentials
  const telegraphPayload = isTelegraph.value
    ? {
        config: {
          short_name: telegraphShortName.value.trim() || accountName.value.trim().slice(0, 32),
          author_name: telegraphAuthorName.value.trim(),
          author_url: telegraphAuthorUrl.value.trim() || null,
          ...(telegraphAccessToken.value.trim() ? { access_token: telegraphAccessToken.value.trim() } : {}),
          ...(hasToken || shouldAutoCreate ? { auto_publish_enabled: telegraphAutoPublish.value } : {}),
        },
        createAccountIfMissing: shouldAutoCreate,
      }
    : undefined
  const wordpressComPayload: WordPressComAppSettingsInput | undefined = isWordPressCom.value
    ? {
        client_id: wpClientId.value.trim(),
        ...(wpClientSecret.value.trim() ? { client_secret: wpClientSecret.value.trim() } : {}),
        timezone: wpTimezone.value.trim() || 'Asia/Manila',
      }
    : undefined
  try {
    emit('save', {
      account_name: accountName.value.trim(),
      platform_id: platformId.value,
      profile_url: profileUrl.value.trim() || (isTelegraph.value ? 'https://telegra.ph' : null),
      notes: notes.value.trim(),
      ai_instructions: aiInstructions.value.trim() || null,
      ...(articleLengthChanged ? { article_min_words: minimum, article_max_words: maximum } : {}),
      ...(category.value === 'editorial' ? { featured_image_enabled: featuredImageEnabled.value } : {}),
      is_active: enabled.value,
      assigned_website_ids: [],
      ...buildAccountPostingLimitPayload(limits, props.medium),
    }, telegraphPayload, wordpressComPayload)
  }
  catch (error) {
    if (!(error instanceof Error)) throw error
    invalid.value = error.message
  }
}
</script>

<template>
  <UModal
    :open="open"
    :title="medium ? 'Edit medium' : 'Add medium'"
    :dismissible="!saving && !platformSaving"
    :unmount-on-hide="true"
    @update:open="handleOpenChange"
  >
    <template #body>
      <form class="space-y-4" @submit.prevent="submit">
        <label class="block space-y-1 text-sm">
          <span class="font-medium">Account name</span>
          <UInput v-model="accountName" required maxlength="150" placeholder="Facebook Social Rules" class="w-full" />
        </label>
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="space-y-1 text-sm">
            <span class="font-medium">Category</span>
            <select v-model="category" :disabled="!!medium" class="w-full rounded-md border border-default bg-default px-3 py-2">
              <option v-for="(label, value) in mediumCategories" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
          <div class="space-y-1 text-sm">
            <div class="flex items-center justify-between gap-2">
              <label for="medium-platform-select" class="font-medium">Platform</label>
              <UButton
                v-if="!medium"
                type="button"
                size="xs"
                color="neutral"
                variant="link"
                class="px-0"
                @click="addingPlatform = !addingPlatform; platformError = ''"
              >
                {{ addingPlatform ? 'Cancel' : '+ Add platform' }}
              </UButton>
            </div>
            <select id="medium-platform-select" v-model="platformId" required class="w-full rounded-md border border-default bg-default px-3 py-2">
              <option :value="null" disabled>Select a platform</option>
              <option
                v-for="platform in availablePlatforms"
                :key="platform.id"
                :value="platform.id"
                :disabled="isTakenSocialPlatform(platform.id)"
              >
                {{ platform.name }}{{ isTakenSocialPlatform(platform.id) ? ' (Shared medium already exists)' : '' }}
              </option>
            </select>
          </div>
        </div>

        <UAlert
          v-if="category === 'social'"
          color="info"
          variant="subtle"
          description="Each social platform uses one shared medium across all websites. Connecting a website's social account automatically links to this medium and uses its settings."
        />

        <div v-if="addingPlatform" class="space-y-2.5 rounded-lg border border-default bg-slate-50/60 p-3 dark:bg-slate-900/50">
          <p class="text-xs font-medium">New {{ mediumCategories[category].toLowerCase() }} platform</p>
          <div class="grid gap-2 sm:grid-cols-2">
            <label class="space-y-1 text-xs">
              <span>Platform name</span>
              <UInput v-model="newPlatformName" maxlength="120" placeholder="Threads" class="w-full" />
            </label>
            <label class="space-y-1 text-xs">
              <span>Platform key</span>
              <UInput
                v-model="newPlatformKey"
                pattern="[a-z0-9_]+"
                maxlength="64"
                placeholder="threads"
                class="w-full"
                @update:model-value="keyEdited = true"
              />
            </label>
          </div>
          <UAlert v-if="platformError" color="error" variant="soft" :description="platformError" />
          <div class="flex justify-end gap-2">
            <UButton type="button" size="xs" color="neutral" variant="outline" :disabled="platformSaving" @click="addingPlatform = false">
              Close
            </UButton>
            <UButton type="button" size="xs" :loading="platformSaving" @click="createInlinePlatform">
              Create platform
            </UButton>
          </div>
        </div>

        <label class="block space-y-1 text-sm">
          <span class="font-medium">Profile link</span>
          <UInput v-model="profileUrl" type="url" maxlength="2048" placeholder="https://example.com" class="w-full" />
        </label>

        <fieldset v-if="category === 'editorial'" class="space-y-2 rounded-lg border border-default p-3">
          <legend class="px-1 text-sm font-medium">Article length</legend>
          <div class="grid grid-cols-2 gap-2">
            <label class="space-y-1 text-xs">
              <span>Minimum words</span>
              <UInput
                :model-value="articleMinWords"
                type="number" min="300" max="3000" step="1" placeholder="300" class="w-full"
                @keydown.enter.prevent
                @update:model-value="articleMinWords = String($event ?? '')"
              />
            </label>
            <label class="space-y-1 text-xs">
              <span>Maximum words</span>
              <UInput
                :model-value="articleMaxWords"
                type="number" min="300" max="3000" step="1" placeholder="500" class="w-full"
                @keydown.enter.prevent
                @update:model-value="articleMaxWords = String($event ?? '')"
              />
            </label>
          </div>
          <p class="text-xs text-muted">Leave both blank to use the article’s default length.</p>
          <label class="flex items-center justify-between gap-3 border-t border-default pt-2.5 text-xs">
            <span>
              <span class="block font-medium">Featured image</span>
              <span class="text-muted">Include an AI-generated featured image during article generation.</span>
            </span>
            <USwitch v-model="featuredImageEnabled" />
          </label>
        </fieldset>

        <WordPressComSettings
          v-if="isWordPressCom"
          v-model:client-id="wpClientId"
          v-model:client-secret="wpClientSecret"
          v-model:timezone="wpTimezone"
          :medium="medium"
          :websites="websites"
        />

        <fieldset v-if="isTelegraph" class="space-y-3 rounded-lg border border-default bg-slate-50/50 p-3 dark:bg-slate-900/40">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <legend class="px-1 text-sm font-medium">Telegraph (telegra.ph) auto-publish</legend>
            <UBadge
              v-if="medium?.telegraph?.configured"
              size="xs"
              variant="soft"
              :color="medium.telegraph.connection_status === 'connected' ? 'success' : medium.telegraph.connection_status === 'error' ? 'error' : 'neutral'"
            >
              {{ medium.telegraph.connection_status }}
            </UBadge>
          </div>
          <div class="grid gap-3 sm:grid-cols-2">
            <label class="space-y-1 text-xs">
              <span>Account short name</span>
              <UInput v-model="telegraphShortName" maxlength="32" :placeholder="accountName || 'ContentHub'" class="w-full" />
            </label>
            <label class="space-y-1 text-xs">
              <span>Author name</span>
              <UInput v-model="telegraphAuthorName" maxlength="128" placeholder="Editorial Desk" class="w-full" />
            </label>
            <label class="space-y-1 text-xs">
              <span>Author URL (optional)</span>
              <UInput v-model="telegraphAuthorUrl" type="url" maxlength="512" placeholder="https://example.com" class="w-full" />
            </label>
            <label class="space-y-1 text-xs">
              <span>{{ medium?.telegraph?.has_credentials ? 'Replace access token (optional)' : 'Existing access token (optional)' }}</span>
              <UInput
                v-model="telegraphAccessToken"
                type="password"
                autocomplete="new-password"
                :placeholder="medium?.telegraph?.has_credentials ? 'Saved (paste 60-char hex token to replace)' : '60-char hex access_token (or leave blank)'"
                class="w-full"
              />
              <span class="block text-[11px] text-muted">
                Use the 60-char hex access_token from Telegraph (not the edit.telegra.ph/auth/... login URL).
              </span>
            </label>
          </div>
          <div v-if="!medium?.telegraph?.has_credentials && !telegraphAccessToken.trim()" class="flex flex-wrap items-center justify-between gap-2">
            <label class="flex items-center gap-2 text-xs">
              <USwitch v-model="telegraphAutoCreateAccount" />
              Create Telegraph account automatically on save
            </label>
            <UButton
              v-if="medium"
              type="button"
              size="xs"
              color="neutral"
              variant="outline"
              :loading="telegraphBusy"
              @click="emit('telegraphAction', 'create-account', medium.id)"
            >
              Create account now
            </UButton>
          </div>
          <div v-if="medium && medium.telegraph?.has_credentials" class="flex flex-wrap items-center gap-2">
            <UButton
              type="button"
              size="xs"
              color="neutral"
              variant="outline"
              :loading="telegraphBusy"
              @click="emit('telegraphAction', 'test', medium.id)"
            >
              Test Telegraph connection
            </UButton>
            <UButton
              v-if="medium.telegraph.connection_status === 'error'"
              type="button"
              size="xs"
              color="primary"
              variant="soft"
              :loading="telegraphBusy"
              @click="emit('telegraphAction', 'create-account', medium.id)"
            >
              Create new Telegraph account
            </UButton>
            <span class="text-xs text-muted">
              {{ medium.telegraph.connection_status === 'error'
                ? 'Saved token failed verification. Paste a valid hex access_token above or create a new account.'
                : 'Token stored encrypted.' }}
            </span>
          </div>
          <label class="flex items-center gap-2 text-xs">
            <USwitch
              v-model="telegraphAutoPublish"
              :disabled="!medium?.telegraph?.has_credentials && !telegraphAccessToken.trim() && !telegraphAutoCreateAccount"
            />
            <span>Automatically approve and schedule Telegraph drafts from approved topics. You can always approve a finished draft yourself to schedule it.</span>
          </label>
        </fieldset>

        <fieldset class="space-y-3 rounded-lg border border-default p-3">
          <legend class="px-1 text-sm font-medium">Posting limits</legend>
          <p class="text-xs text-muted">
            Use one frequency per post type. Enter 0 to turn it off or leave the count blank for no limit.
          </p>
          <div class="grid gap-4 sm:grid-cols-2">
            <div v-for="field in postTypeRows" :key="field.key" class="space-y-2 text-sm">
              <span class="block font-medium">{{ field.label }}</span>
              <div v-if="limits[field.key].reviewAction" class="space-y-2 rounded-md border border-warning/40 p-2 text-xs">
                <p class="font-medium text-warning">Review existing limits</p>
                <p class="text-muted">Current limits {{ formatActivePostingLimit(medium, field.key) }}</p>
                <div v-if="limits[field.key].reviewAction === 'keep'" class="flex flex-wrap gap-1">
                  <UButton type="button" size="xs" color="neutral" variant="outline" @click="limits[field.key].reviewAction = 'replace'">Set a new limit</UButton>
                  <UButton type="button" size="xs" color="neutral" variant="ghost" @click="limits[field.key].reviewAction = 'clear'">Remove these limits</UButton>
                </div>
                <template v-else>
                  <p v-if="limits[field.key].reviewAction === 'clear'">Saving will remove these account limits.</p>
                  <UButton type="button" size="xs" color="neutral" variant="ghost" @click="limits[field.key] = readAccountPostingLimit(medium, field.key)">Keep current limits</UButton>
                </template>
              </div>
              <template v-if="!limits[field.key].reviewAction || limits[field.key].reviewAction === 'replace'">
                <div class="grid grid-cols-2 gap-2">
                  <label class="space-y-1 text-xs">
                    <span>Count</span>
                    <UInput
                      :model-value="limits[field.key].count"
                      type="number" min="0" max="2147483647" step="1"
                      placeholder="Unset" :required="limits[field.key].reviewAction === 'replace'" :aria-label="`${field.label} count`"
                      class="w-full"
                      @keydown.enter.prevent
                      @update:model-value="limits[field.key].count = String($event ?? '')"
                    />
                  </label>
                  <label class="space-y-1 text-xs">
                    <span>Frequency</span>
                    <select
                      v-model="limits[field.key].frequency"
                      :aria-label="`${field.label} frequency`"
                      class="h-8 w-full rounded-md border border-default bg-default px-2.5 py-1 text-sm text-default"
                    >
                      <option
                        v-for="option in postingFrequencies"
                        :key="option.value"
                        :value="option.value"
                      >
                        {{ option.label }}
                      </option>
                    </select>
                  </label>
                </div>
                <p class="min-h-4 text-xs text-muted" aria-live="polite">{{ accountWeeklyTotal(limits[field.key].count, limits[field.key].frequency) }}</p>
              </template>
            </div>
          </div>
        </fieldset>

        <p class="text-xs text-muted">
          Scope: applies automatically to all active websites.
        </p>

        <label class="block space-y-1 text-sm">
          <span class="font-medium">AI instructions</span>
          <UTextarea
            v-model="aiInstructions"
            :rows="3"
            maxlength="8000"
            placeholder="e.g. Make it technical, compare edge cases, and keep formatting concise."
            class="w-full"
          />
          <span class="block text-xs text-muted">
            Guides tone, structure, and style when generating content for this medium.
          </span>
        </label>

        <label class="block space-y-1 text-sm">
          <span class="font-medium">Notes</span>
          <UTextarea v-model="notes" :rows="3" maxlength="8000" class="w-full" />
        </label>
        <label class="flex items-center gap-2 text-sm">
          <USwitch v-model="enabled" />
          Active
        </label>
        <UAlert v-if="invalid || error" color="error" variant="soft" :description="invalid || error" />
        <div class="flex justify-end gap-2">
          <UButton type="button" color="neutral" variant="outline" :disabled="platformSaving" @click="closeEditor">Cancel</UButton>
          <UButton type="submit" :loading="saving" :disabled="platformSaving">Save medium</UButton>
        </div>
      </form>
    </template>
  </UModal>
</template>
