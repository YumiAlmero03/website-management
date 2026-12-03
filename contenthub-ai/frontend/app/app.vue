<script setup lang="ts">
import { ensureCopyActionOnToast } from '~/utils/toastCopy'

const { toasts, update } = useToast()

watch(
  toasts,
  (list) => {
    let changed = false
    const next = list.map((item) => {
      const enhanced = ensureCopyActionOnToast(item, update)
      if (enhanced) {
        changed = true
        return enhanced
      }
      return item
    })
    if (changed) {
      toasts.value = next
    }
  },
  { immediate: true, flush: 'sync' },
)
</script>

<template>
  <UApp>
    <NuxtLayout>
      <NuxtPage />
    </NuxtLayout>
  </UApp>
</template>
