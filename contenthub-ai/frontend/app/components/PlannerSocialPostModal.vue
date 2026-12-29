<script setup lang="ts">
import { Check, ExternalLink, ImagePlus, Link2, RefreshCw, Sparkles } from 'lucide-vue-next'
import { socialApprovalLabel, type WeeklyPlannerCard } from '~/utils/weeklyPlanner'
import { publicHttpLink } from '~/utils/mediums'
import { formatDateTime } from '~/utils/format'

const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{
  card: WeeklyPlannerCard | null
  busy: boolean
  generatingImage?: boolean
  loadError: string
}>()
const emit = defineEmits<{
  approve: []
  retry: [slotId: number]
  generateImage: [postId: number]
  refresh: []
}>()

const slot = computed(() => props.card?.slot)
const post = computed(() => props.card?.socialPost)
const backlink = computed(() => props.card?.contentType === 'backlink')
const url = computed(() => publicHttpLink(props.card?.targetUrl))
const canRetry = computed(() => slot.value && ['failed', 'cancelled', 'awaiting_source_update'].includes(slot.value.status))
const scheduled = computed(() => props.card?.scheduledAtIso
  ? formatDateTime(props.card.scheduledAtIso, 'Asia/Manila')
  : 'Unscheduled')
const media = computed(() => {
  const items = (post.value?.media_attachments ?? [])
    .flatMap(item => item.preview_url ? [{ url: item.preview_url, alt: item.alt_text }] : [])
  if (items.length || !post.value?.featured_image_url) return items
  return [{ url: post.value.featured_image_url, alt: post.value.title }]
})
const imageGenerationFailed = computed(() => {
  if (!post.value || backlink.value || media.value.length > 0) return false
  return (post.value.validation_warnings ?? []).some(w =>
    w.toLowerCase().includes('image generation failed'),
  )
})
const otherWarnings = computed(() =>
  (post.value?.validation_warnings ?? []).filter(w =>
    !(imageGenerationFailed.value && w.toLowerCase().includes('image generation failed')),
  ),
)
</script>

<template>
  <UModal
    v-model:open="open"
    :title="post || slot?.social_post_id ? 'Social post' : 'Social topic'"
    :description="card ? `${card.platformName} · ${card.accountName}` : 'Weekly plan'"
    :ui="{ content: 'sm:max-w-xl' }"
  >
    <template #body>
      <div v-if="card" class="space-y-4 text-sm">
        <div class="flex flex-wrap items-center gap-2">
          <UBadge color="neutral" variant="subtle">{{ card.contentTypeLabel }}</UBadge>
          <UBadge :color="card.statusBucket === 'failed' ? 'error' : card.approvable ? 'warning' : 'success'" variant="soft" class="capitalize">
            {{ card.statusLabel }}
          </UBadge>
          <span class="ml-auto text-xs text-muted">{{ scheduled }}</span>
        </div>

        <template v-if="post">
          <SocialPostPreviewCard
            :platform-key="post.platform_key"
            :platform-display-name="post.platform_display_name"
            :website-name="card.websiteName"
            :profile-name="post.social_profile_name"
            :title="post.title"
            :caption="post.caption"
            :cta-text="post.cta_text"
            :hashtags="post.hashtags"
            :source-url="url"
            :source-title="post.source_title"
            :media-items="media"
            :timestamp-label="scheduled"
          />
          <div class="flex flex-wrap justify-between gap-2 text-xs text-muted">
            <span>{{ card.websiteName }} · Version {{ post.current_version }}</span>
            <span>{{ post.character_count }}{{ post.character_limit ? ' / ' + post.character_limit : '' }} characters</span>
          </div>
          <div
            v-if="imageGenerationFailed"
            class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300/80 bg-amber-50/70 px-3 py-2 text-xs dark:border-amber-700/60 dark:bg-amber-950/30"
          >
            <span class="text-amber-800 dark:text-amber-200">
              Image generation failed for this post.
            </span>
            <UButton
              size="xs"
              color="primary"
              variant="soft"
              :loading="generatingImage"
              :disabled="busy || generatingImage"
              @click="emit('generateImage', post.id)"
            >
              <ImagePlus class="size-3.5" />
              Generate image
            </UButton>
          </div>
          <p v-for="warning in otherWarnings" :key="warning" class="text-xs text-warning">
            {{ warning }}
          </p>
          <p v-if="post.banned_word_violations?.length" class="text-sm text-error">
            Edit the flagged wording in Social Media before approval.
          </p>
          <p v-if="card.approvable" class="text-xs text-muted">
            <template v-if="!post.scheduled_for">Choose a publishing time after approval.</template>
            <template v-else-if="post.publishing_method === 'manual'">Approval sets a reminder. You’ll post this manually.</template>
            <template v-else>Approval queues this version for automatic publishing. If the planned time has passed, the worker can publish it immediately.</template>
          </p>
        </template>
        <template v-else-if="slot">
          <div v-if="slot.proposal_title || slot.proposal_summary" class="space-y-2">
            <p class="text-xs text-muted">{{ card.websiteName }}</p>
            <h3 class="text-base font-semibold leading-snug text-highlighted">{{ slot.proposal_title || slot.proposal_keyword }}</h3>
            <p v-if="slot.proposal_keyword" class="text-xs font-medium text-primary">{{ slot.proposal_keyword }}</p>
            <p class="whitespace-pre-line break-words text-sm leading-relaxed text-toned">{{ slot.proposal_summary }}</p>
          </div>
          <div v-if="slot.status === 'expired'" class="text-sm text-warning">
            The planned time has passed. Generate a new plan for an upcoming date.
          </div>
          <p v-else-if="loadError || slot.error" role="alert" class="text-sm text-error">{{ loadError || slot.error }}</p>
          <div v-else-if="card.approvable" class="flex gap-3 rounded-lg border border-default bg-elevated/50 p-3">
            <component :is="backlink ? Link2 : ImagePlus" class="mt-0.5 size-4 shrink-0 text-primary" />
            <div class="space-y-1">
              <p class="font-medium">{{ backlink ? 'Use the linked page’s image' : 'Generate a new image' }}</p>
              <p class="text-xs leading-relaxed text-muted">
                {{ backlink
                  ? 'Approval creates a post with the URL and its featured image when available.'
                  : 'Approval creates a caption and an image based on this topic.' }}
                Approve the finished post here to schedule it.
              </p>
            </div>
          </div>
          <div v-else class="flex gap-2 text-sm text-muted" role="status">
            <RefreshCw class="mt-0.5 size-4 shrink-0 animate-spin" />
            <span v-if="slot.social_post_id">Loading the finished post…</span>
            <span v-else-if="slot.approved_for_generation">Topic approved. Your draft is in the generation queue.</span>
            <span v-else>The planner is preparing a topic for review.</span>
          </div>
        </template>
        <a v-if="url" :href="url" target="_blank" rel="noopener noreferrer" class="flex items-start gap-2 break-all text-xs text-primary hover:underline">
          <ExternalLink class="size-4 shrink-0" />{{ url }}
        </a>
      </div>
      <p v-else class="text-sm text-muted">This item is no longer in the plan.</p>
    </template>
    <template #footer>
      <div class="flex w-full flex-wrap items-center justify-end gap-2">
        <UButton v-if="post" :to="{ path: '/social-media', query: { post_id: post.id } }" variant="link" color="neutral" class="mr-auto">
          Open in Social Media
        </UButton>
        <UButton v-else-if="slot && !card?.approvable" variant="ghost" color="neutral" class="mr-auto" :disabled="busy" @click="emit('refresh')">
          Refresh
        </UButton>
        <UButton color="neutral" variant="outline" @click="open = false">Close</UButton>
        <UButton v-if="card?.approvable" color="primary" :loading="busy" :disabled="!!post?.banned_word_violations?.length" @click="emit('approve')">
          <component :is="post ? Check : Sparkles" class="size-4" />
          {{ post ? socialApprovalLabel(post) : 'Approve & generate' }}
        </UButton>
        <UButton v-else-if="canRetry && slot" :loading="busy" @click="emit('retry', slot.id)">
          {{ slot.approved_for_generation ? 'Retry generation' : 'Retry topic selection' }}
        </UButton>
      </div>
    </template>
  </UModal>
</template>
