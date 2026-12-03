<script setup lang="ts">
import type { ContentSource, ContentSourceInput, ContentSourceType, ContentSourceUsageMode } from '~/types/contentSources'
import type { Medium } from '~/types/mediums'
import { publicHttpLink } from '~/utils/mediums'
import { sourceTypes, sourceUsageModes } from '~/utils/contentSources'

const props = defineProps<{
  source: ContentSource | null
  mediums: Medium[]
  websites: { id: number; name: string }[]
  saving: boolean
  error: string
}>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ save: [input: ContentSourceInput] }>()

const name = ref('')
const type = ref<ContentSourceType>('rss_feed')
const url = ref('')
const usage = ref<ContentSourceUsageMode[]>([])
const instructions = ref('')
const platformInstructions = ref<{ key: string; instructions: string }[]>([])
const interval = ref('1440')
const active = ref(true)
const websiteIds = ref<number[]>([])
const mediumIds = ref<number[]>([])
const invalid = ref('')

const platformOptions = computed(() => [...new Map([
  ['editorial', 'Editorial'],
  ...props.mediums.map(medium => [medium.platform_key, medium.platform_name] as const),
])])

watch(() => [open.value, props.source] as const, ([visible, source]) => {
  if (!visible) return
  name.value = source?.name ?? ''
  type.value = source?.source_type ?? 'rss_feed'
  url.value = source?.source_url ?? ''
  usage.value = [...(source?.usage_modes ?? ['use_reference'])]
  instructions.value = source?.instructions ?? ''
  platformInstructions.value = Object.entries(source?.platform_instructions ?? {})
    .map(([key, instructions]) => ({ key, instructions }))
  interval.value = String(source?.refresh_interval_minutes ?? 1440)
  active.value = source?.is_active ?? true
  websiteIds.value = [...(source?.website_ids ?? [])]
  mediumIds.value = [...(source?.medium_ids ?? [])]
  invalid.value = ''
})

function submit() {
  invalid.value = ''
  const frequency = Number(interval.value)
  if (!name.value.trim() || !usage.value.length) {
    invalid.value = 'Enter a source name and choose at least one usage mode.'
    return
  }
  if ((!url.value.trim() && !['manual_reference', 'custom'].includes(type.value)) || (url.value.trim() && !publicHttpLink(url.value.trim()))) {
    invalid.value = 'Enter a valid HTTP or HTTPS source URL.'
    return
  }
  if (!Number.isInteger(frequency) || frequency < 15 || frequency > 525600) {
    invalid.value = 'Enter a whole refresh interval between 15 and 525600 minutes.'
    return
  }
  if (type.value !== 'sports_schedule' && usage.value.includes('extract_schedule')) {
    invalid.value = 'Choose a sports schedule source to extract schedules.'
    return
  }
  if (platformInstructions.value.length > 30) {
    invalid.value = 'Use up to 30 platform instruction entries.'
    return
  }
  const perPlatform: Record<string, string> = {}
  for (const entry of platformInstructions.value) {
    const key = entry.key.trim().toLowerCase()
    const text = entry.instructions.trim()
    if (!key && !text) continue
    if (!key || !text || !/^[a-z][a-z0-9_-]{0,63}$/.test(key) || Object.hasOwn(perPlatform, key)) {
      invalid.value = 'Set a unique platform key and instructions for each entry.'
      return
    }
    perPlatform[key] = text
  }
  emit('save', {
    name: name.value.trim(),
    source_type: type.value,
    source_url: url.value.trim() || null,
    usage_modes: [...usage.value],
    instructions: instructions.value.trim() || null,
    platform_instructions: perPlatform,
    refresh_interval_minutes: frequency,
    is_active: active.value,
    website_ids: [...websiteIds.value],
    medium_ids: [...mediumIds.value],
  })
}

function addInstruction() {
  platformInstructions.value.push({ key: '', instructions: '' })
}
</script>

<template>
  <UModal v-model:open="open" :title="source ? 'Edit content source' : 'Add content source'" :dismissible="!saving" :ui="{ content: 'sm:max-w-2xl' }">
    <template #body>
      <form class="space-y-4" @submit.prevent="submit">
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="space-y-1 text-sm">
            <span>Source name</span>
            <UInput v-model="name" maxlength="160" required placeholder="Daily basketball schedule" class="w-full" />
          </label>
          <label class="space-y-1 text-sm">
            <span>Source type</span>
            <select v-model="type" class="w-full rounded-md border border-default bg-default px-3 py-2">
              <option v-for="(label, value) in sourceTypes" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
        </div>
        <label class="block space-y-1 text-sm">
          <span>Source URL</span>
          <UInput v-model="url" type="url" maxlength="2048" :required="!['manual_reference', 'custom'].includes(type)" placeholder="https://example.com/feed" class="w-full" />
        </label>
        <fieldset class="space-y-2 rounded-md border border-default p-3">
          <legend class="px-1 text-sm font-medium">Usage modes</legend>
          <div class="grid gap-2 sm:grid-cols-2">
            <label v-for="(label, value) in sourceUsageModes" :key="value" class="flex items-center gap-2 text-xs">
              <input v-model="usage" type="checkbox" :value="value" class="accent-primary"> {{ label }}
            </label>
          </div>
        </fieldset>
        <div class="grid gap-3 sm:grid-cols-2">
          <fieldset class="space-y-2">
            <legend class="text-sm font-medium">Assigned websites</legend>
            <div class="grid max-h-32 gap-2 overflow-auto rounded-md border border-default p-2">
              <label v-for="site in websites" :key="site.id" class="flex items-start gap-2 text-xs">
                <input v-model="websiteIds" type="checkbox" :value="site.id" class="mt-0.5 accent-primary"> {{ site.name }}
              </label>
              <p v-if="!websites.length" class="text-xs text-muted">No websites registered.</p>
            </div>
          </fieldset>
          <fieldset class="space-y-2">
            <legend class="text-sm font-medium">Assigned mediums</legend>
            <div class="grid max-h-32 gap-2 overflow-auto rounded-md border border-default p-2">
              <label v-for="medium in mediums" :key="medium.id" class="flex items-start gap-2 text-xs">
                <input v-model="mediumIds" type="checkbox" :value="medium.id" class="mt-0.5 accent-primary">
                {{ medium.account_name }}
              </label>
              <p v-if="!mediums.length" class="text-xs text-muted">No mediums registered.</p>
            </div>
          </fieldset>
        </div>
        <label class="block space-y-1 text-sm">
          <span>General instructions</span>
          <UTextarea v-model="instructions" :rows="3" maxlength="4000" placeholder="Use confirmed schedules to prepare discussion topics." class="w-full" />
        </label>
        <fieldset class="space-y-2 rounded-md border border-default p-3">
          <legend class="px-1 text-sm font-medium">Platform-specific instructions</legend>
          <div
            v-for="(entry, index) in platformInstructions"
            :key="index"
            class="space-y-2 border-b border-default pb-2"
          >
            <div class="flex items-center gap-2">
              <UInput
                v-model="entry.key"
                list="source-platform-keys"
                :aria-label="`Platform key ${index + 1}`"
                placeholder="facebook"
                maxlength="64"
                class="flex-1"
              />
              <UButton type="button" size="xs" color="error" variant="ghost" @click="platformInstructions.splice(index, 1)">Remove</UButton>
            </div>
            <UTextarea
              v-model="entry.instructions"
              :aria-label="`Platform instructions ${index + 1}`"
              :rows="2"
              maxlength="4000"
              class="w-full"
            />
          </div>
          <datalist id="source-platform-keys">
            <option v-for="[key, label] in platformOptions" :key="key" :value="key">{{ label }}</option>
          </datalist>
          <UButton type="button" size="xs" color="neutral" variant="outline" @click="addInstruction">Add platform instructions</UButton>
        </fieldset>
        <div class="flex flex-wrap items-end gap-4">
          <label class="space-y-1 text-sm">
            <span class="block">Refresh interval in minutes</span>
            <UInput v-model="interval" type="number" min="15" max="525600" step="1" required />
          </label>
          <label class="flex items-center gap-2 pb-1.5 text-sm"><USwitch v-model="active" /> Active</label>
        </div>
        <UAlert v-if="invalid || error" color="error" variant="soft" :description="invalid || error" />
        <div class="flex justify-end gap-2">
          <UButton type="button" color="neutral" variant="outline" :disabled="saving" @click="open = false">Cancel</UButton>
          <UButton type="submit" :loading="saving">Save source</UButton>
        </div>
      </form>
    </template>
  </UModal>
</template>
