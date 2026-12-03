<script setup lang="ts">
import type { Medium, MediumCategory, MediumInput, MediumPlatform } from '~/types/mediums'
import { mediumCategories, parsePostingLimit, publicHttpLink } from '~/utils/mediums'

const props = defineProps<{
  medium: Medium | null
  category: MediumCategory
  platforms: MediumPlatform[]
  websites: { id: number; name: string }[]
  saving: boolean
  error: string
}>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ save: [input: MediumInput] }>()

const category = ref<MediumCategory>(props.category)
const platformId = ref<number | null>(null)
const accountName = ref('')
const profileUrl = ref('')
const notes = ref('')
const enabled = ref(true)
const assignedWebsiteIds = ref<number[]>([])
const invalid = ref('')
const fields = [
  { key: 'backlink_posts_per_day', label: 'Backlink posts per day' },
  { key: 'backlink_posts_per_month', label: 'Backlink posts per month' },
  { key: 'random_posts_per_day', label: 'Random posts per day' },
  { key: 'random_posts_per_month', label: 'Random posts per month' },
] as const
const limits = reactive<Record<(typeof fields)[number]['key'], string>>({
  backlink_posts_per_day: '',
  backlink_posts_per_month: '',
  random_posts_per_day: '',
  random_posts_per_month: '',
})

const availablePlatforms = computed(() => props.platforms.filter(platform =>
  platform.category === category.value && (platform.is_active || platform.id === props.medium?.platform_id),
))

watch(() => [open.value, props.medium] as const, ([visible, medium]) => {
  if (!visible) return
  category.value = medium?.category ?? props.category
  platformId.value = medium?.platform_id ?? null
  accountName.value = medium?.account_name ?? ''
  profileUrl.value = medium?.profile_url ?? ''
  notes.value = medium?.notes ?? ''
  enabled.value = medium?.is_active ?? true
  assignedWebsiteIds.value = [...(medium?.assigned_website_ids ?? [])]
  for (const { key } of fields) limits[key] = String(medium?.[key] ?? '')
  invalid.value = ''
})

watch(category, () => {
  if (!availablePlatforms.value.some(platform => platform.id === platformId.value)) platformId.value = null
})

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
  try {
    emit('save', {
      account_name: accountName.value.trim(),
      platform_id: platformId.value,
      profile_url: profileUrl.value.trim() || null,
      notes: notes.value.trim(),
      is_active: enabled.value,
      assigned_website_ids: [...assignedWebsiteIds.value],
      backlink_posts_per_day: parsePostingLimit(limits.backlink_posts_per_day),
      backlink_posts_per_month: parsePostingLimit(limits.backlink_posts_per_month),
      random_posts_per_day: parsePostingLimit(limits.random_posts_per_day),
      random_posts_per_month: parsePostingLimit(limits.random_posts_per_month),
    })
  }
  catch (error) {
    if (!(error instanceof Error)) throw error
    invalid.value = error.message
  }
}
</script>

<template>
  <UModal v-model:open="open" :title="medium ? 'Edit medium' : 'Add medium'" :dismissible="!saving">
    <template #body>
      <form class="space-y-4" @submit.prevent="submit">
        <label class="block space-y-1 text-sm">
          <span class="font-medium">Account name</span>
          <UInput v-model="accountName" required maxlength="150" placeholder="WordPress Blog 01" class="w-full" />
        </label>
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="space-y-1 text-sm">
            <span class="font-medium">Category</span>
            <select v-model="category" :disabled="!!medium" class="w-full rounded-md border border-default bg-default px-3 py-2">
              <option v-for="(label, value) in mediumCategories" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
          <label class="space-y-1 text-sm">
            <span class="font-medium">Platform</span>
            <select v-model="platformId" required class="w-full rounded-md border border-default bg-default px-3 py-2">
              <option :value="null" disabled>Select a platform</option>
              <option v-for="platform in availablePlatforms" :key="platform.id" :value="platform.id">{{ platform.name }}</option>
            </select>
          </label>
        </div>
        <label class="block space-y-1 text-sm">
          <span class="font-medium">Profile link</span>
          <UInput v-model="profileUrl" type="url" maxlength="2048" placeholder="https://example.com" class="w-full" />
        </label>
        <fieldset class="space-y-2 rounded-lg border border-default p-3">
          <legend class="px-1 text-sm font-medium">Posting limits</legend>
          <p class="text-xs text-muted">
            Daily and monthly limits both apply across assigned websites. Leave a field blank for no limit, or enter 0 to turn off that posting target.
          </p>
          <div class="grid gap-3 sm:grid-cols-2">
            <label v-for="field in fields" :key="field.key" class="space-y-1 text-sm">
              <span>{{ field.label }}</span>
              <UInput v-model="limits[field.key]" type="number" min="0" step="1" placeholder="Unset" class="w-full" />
            </label>
          </div>
        </fieldset>
        <fieldset class="space-y-2">
          <legend class="text-sm font-medium">Assigned websites</legend>
          <p v-if="!websites.length" class="text-xs text-muted">No registered websites.</p>
          <div v-else class="grid max-h-36 gap-2 overflow-auto rounded-md border border-default p-2 sm:grid-cols-2">
            <label v-for="site in websites" :key="site.id" class="flex items-start gap-2 text-xs">
              <input v-model="assignedWebsiteIds" type="checkbox" :value="site.id" class="mt-0.5 accent-primary">
              {{ site.name }}
            </label>
          </div>
        </fieldset>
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
          <UButton type="button" color="neutral" variant="outline" :disabled="saving" @click="open = false">Cancel</UButton>
          <UButton type="submit" :loading="saving">Save medium</UButton>
        </div>
      </form>
    </template>
  </UModal>
</template>
