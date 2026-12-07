<script setup lang="ts">
import type { MediumCategory, MediumPlatform } from '~/types/mediums'
import { mediumCategories, slugifyPlatformKey } from '~/utils/mediums'
import { extractErrorMessage } from '~/utils/format'

const props = defineProps<{ platforms: MediumPlatform[] }>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ changed: [] }>()
const api = useMediumsApi()

const category = ref<MediumCategory>('editorial')
const editing = ref<MediumPlatform | null>(null)
const displayName = ref('')
const key = ref('')
const keyEdited = ref(false)
const saving = ref(false)
const error = ref('')
const visible = computed(() => props.platforms.filter(platform => platform.category === category.value))

function reset() {
  editing.value = null
  displayName.value = ''
  key.value = ''
  keyEdited.value = false
  error.value = ''
}

watch(category, reset)
watch(open, reset)
watch(displayName, (name) => {
  if (!editing.value && !keyEdited.value) {
    key.value = slugifyPlatformKey(name)
  }
})

function edit(platform: MediumPlatform) {
  editing.value = platform
  displayName.value = platform.name
  keyEdited.value = false
  error.value = ''
}

async function save() {
  if (!displayName.value.trim()) return
  const normalizedKey = (key.value.trim() || slugifyPlatformKey(displayName.value)).trim()
  if (!editing.value && !/^[a-z0-9_]+$/.test(normalizedKey)) {
    error.value = 'Platform key must use lowercase letters, numbers, and underscores.'
    return
  }
  saving.value = true
  error.value = ''
  try {
    if (editing.value) await api.savePlatform(editing.value.id, { name: displayName.value.trim() })
    else await api.createPlatform({ category: category.value, key: normalizedKey, name: displayName.value.trim(), is_active: true })
    reset()
    emit('changed')
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not save the platform.')
  }
  finally {
    saving.value = false
  }
}

async function toggle(platform: MediumPlatform) {
  saving.value = true
  error.value = ''
  try {
    await api.savePlatform(platform.id, { is_active: !platform.is_active })
    emit('changed')
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not update the platform.')
  }
  finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" title="Medium platforms" :dismissible="!saving">
    <template #body>
      <div class="space-y-4">
        <label class="block space-y-1 text-sm">
          <span class="font-medium">Category</span>
          <select v-model="category" class="w-full rounded-md border border-default bg-default px-3 py-2">
            <option v-for="(label, value) in mediumCategories" :key="value" :value="value">{{ label }}</option>
          </select>
        </label>
        <ul class="max-h-56 divide-y divide-default overflow-auto rounded-md border border-default">
          <li v-for="platform in visible" :key="platform.id" class="flex items-center justify-between gap-2 p-2.5 text-sm">
            <div>
              {{ platform.name }}
              <UBadge v-if="!platform.is_active" color="neutral" variant="soft" size="sm">Disabled</UBadge>
            </div>
            <div class="flex shrink-0 gap-1">
              <UButton size="xs" color="neutral" variant="outline" :disabled="saving" @click="edit(platform)">Rename</UButton>
              <UButton size="xs" color="neutral" variant="ghost" :disabled="saving" @click="toggle(platform)">
                {{ platform.is_active ? 'Disable' : 'Enable' }}
              </UButton>
            </div>
          </li>
          <li v-if="!visible.length" class="p-3 text-xs text-muted">This category has no platforms.</li>
        </ul>
        <form class="space-y-3 rounded-md border border-default p-3" @submit.prevent="save">
          <h3 class="text-sm font-medium">{{ editing ? `Rename ${editing.name}` : 'Add a platform' }}</h3>
          <label class="block space-y-1 text-sm">
            <span>Platform name</span>
            <UInput v-model="displayName" maxlength="120" required class="w-full" />
          </label>
          <label v-if="!editing" class="block space-y-1 text-sm">
            <span>Platform key</span>
            <UInput v-model="key" pattern="[a-z0-9_]+" maxlength="64" required placeholder="custom_community" class="w-full" @update:model-value="keyEdited = true" />
          </label>
          <div class="flex justify-end gap-2">
            <UButton v-if="editing" type="button" size="sm" color="neutral" variant="ghost" :disabled="saving" @click="reset">Cancel edit</UButton>
            <UButton type="submit" size="sm" :loading="saving">{{ editing ? 'Save name' : 'Add platform' }}</UButton>
          </div>
        </form>
        <UAlert v-if="error" color="error" variant="soft" :description="error" />
      </div>
    </template>
  </UModal>
</template>
