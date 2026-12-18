<script setup lang="ts">
import type { AutomationFrequency, AutomationRule, AutomationRuleInput } from '~/types/automation'
import { frequencyLabels, getRuleInput, weekdays } from '~/utils/automation'

const props = defineProps<{
  rule: AutomationRule | null
  saving: boolean
  error: string
}>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ save: [input: AutomationRuleInput] }>()

const input = ref<AutomationRuleInput | null>(null)
const formError = ref('')
const frequencies = Object.entries(frequencyLabels) as [AutomationFrequency, string][]

watch(
  () => [open.value, props.rule] as const,
  ([visible, rule]) => {
    input.value = visible && rule ? getRuleInput(rule) : null
    formError.value = ''
  },
  { immediate: true },
)

watch(() => input.value?.frequency, (frequency) => {
  const current = input.value
  if (current && frequency === 'weekly') current.weekdays = [current.weekdays[0] ?? 0]
})

function submit() {
  const current = input.value
  if (!current || props.saving) return
  formError.value = ''
  if (current.frequency === 'specific_days' && current.weekdays.length === 0) {
    formError.value = 'Choose at least one day.'
    return
  }
  emit('save', {
    ...current,
    timezone: current.timezone.trim(),
    weekdays: [...current.weekdays].sort((a, b) => a - b),
  })
}
</script>

<template>
  <UModal
    v-model:open="open"
    :title="rule ? `Edit ${rule.label} schedule` : 'Edit schedule'"
    :dismissible="!saving"
  >
    <template #body>
      <form v-if="input" class="space-y-5" @submit.prevent="submit">
        <UAlert v-if="rule?.review_reason" color="warning" title="Choose a global schedule" :description="rule.review_reason" />
        <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label class="space-y-1 text-sm">
            <span class="font-medium">Frequency</span>
            <select v-model="input.frequency" class="w-full rounded-md border border-default bg-default px-3 py-2">
              <option v-for="[value, label] in frequencies" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
          <label class="space-y-1 text-sm">
            <span class="font-medium">Schedule timezone</span>
            <UInput v-model="input.timezone" required maxlength="64" placeholder="Asia/Manila" class="w-full" />
          </label>
          <label v-if="input.frequency === 'interval'" class="space-y-1 text-sm">
            <span class="font-medium">Interval in minutes</span>
            <UInput v-model.number="input.interval_minutes" type="number" min="5" step="1" required class="w-full" />
          </label>
          <label v-else class="space-y-1 text-sm">
            <span class="font-medium">{{ input.frequency === 'hourly' ? 'Minute offset within the hour' : 'Local time' }}</span>
            <UInput
              v-if="input.frequency === 'hourly'"
              :model-value="Number(input.time.split(':')[1])"
              type="number"
              min="0"
              max="59"
              step="1"
              required
              class="w-full"
              @update:model-value="input.time = `00:${String($event).padStart(2, '0')}`"
            />
            <UInput v-else v-model="input.time" type="time" required class="w-full" />
          </label>
          <label v-if="input.frequency === 'monthly'" class="space-y-1 text-sm">
            <span class="font-medium">Day of the month</span>
            <UInput v-model.number="input.day_of_month" type="number" min="1" max="28" step="1" required class="w-full" />
          </label>
          <label v-if="input.frequency === 'weekly'" class="space-y-1 text-sm">
            <span class="font-medium">Day of the week</span>
            <select
              v-model.number="input.weekdays[0]"
              class="w-full rounded-md border border-default bg-default px-3 py-2"
            >
              <option v-for="(day, index) in weekdays" :key="day" :value="index">{{ day }}</option>
            </select>
          </label>
        </div>

        <label class="block space-y-1 text-sm">
          <span class="font-medium">Notes</span>
          <UTextarea
            v-model="input.notes"
            :rows="3"
            maxlength="2000"
            placeholder="Check active websites for new pages."
            class="w-full"
          />
          <span class="block text-xs text-muted">
            This schedule applies to all eligible targets.
          </span>
        </label>

        <fieldset v-if="input.frequency === 'specific_days'" class="space-y-2">
          <legend class="text-sm font-medium">Days to run</legend>
          <div class="flex flex-wrap gap-3">
            <label v-for="(day, index) in weekdays" :key="day" class="inline-flex items-center gap-1.5 text-sm">
              <input v-model="input.weekdays" type="checkbox" :value="index" class="accent-primary">
              <span>{{ day }}</span>
            </label>
          </div>
        </fieldset>

        <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label class="space-y-1 text-sm">
            <span class="font-medium">Execution order</span>
            <UInput v-model.number="input.priority" type="number" min="1" max="100" step="1" required class="w-full" />
            <span class="block text-xs text-muted">Lower numbers run first. Prerequisites take precedence.</span>
          </label>
          <label class="space-y-1 text-sm">
            <span class="font-medium">Maximum attempts</span>
            <UInput v-model.number="input.max_attempts" type="number" min="1" max="10" step="1" required class="w-full" />
          </label>
        </div>

        <UAlert v-if="formError || error" color="error" variant="soft" :description="formError || error" />
        <div class="flex justify-end gap-2">
          <UButton type="button" color="neutral" variant="outline" :disabled="saving" @click="open = false">Cancel</UButton>
          <UButton type="submit" color="primary" :loading="saving">Save schedule</UButton>
        </div>
      </form>
    </template>
  </UModal>
</template>
