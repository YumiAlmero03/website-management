<script setup lang="ts">
import {
  Bookmark,
  Globe,
  Heart,
  ImageOff,
  MessageCircle,
  MoreHorizontal,
  RefreshCw,
  Repeat2,
  Send,
  Share2,
  ThumbsUp,
} from 'lucide-vue-next'
import { socialPreviewName } from '~/utils/ai'

export interface PreviewMediaItem {
  url: string
  alt?: string | null
  fileName?: string | null
}

const props = withDefaults(
  defineProps<{
    platformKey?: string | null
    platformDisplayName?: string | null
    profileName?: string | null
    websiteName?: string | null
    title?: string | null
    caption?: string | null
    ctaText?: string | null
    hashtags?: string[]
    sourceUrl?: string | null
    sourceTitle?: string | null
    mediaItems?: PreviewMediaItem[]
    timestampLabel?: string | null
    canRefreshFeaturedImage?: boolean
    refreshingImage?: boolean
    compact?: boolean
  }>(),
  {
    platformKey: 'facebook',
    platformDisplayName: 'Social Post',
    profileName: null,
    websiteName: null,
    title: null,
    caption: '',
    ctaText: null,
    hashtags: () => [],
    sourceUrl: null,
    sourceTitle: null,
    mediaItems: () => [],
    timestampLabel: 'Just now',
    canRefreshFeaturedImage: false,
    refreshingImage: false,
    compact: false,
  },
)

const emit = defineEmits<{
  (e: 'refresh-featured-image'): void
}>()

const brokenUrls = ref<Record<string, boolean>>({})

watch(
  () => props.mediaItems.map((m) => m.url).join('|'),
  () => {
    brokenUrls.value = {}
  },
)

function markBroken(url: string) {
  brokenUrls.value = { ...brokenUrls.value, [url]: true }
}

const normalizedPlatform = computed(() => (props.platformKey || 'custom_social').toLowerCase())

const displayName = computed(() => socialPreviewName(props.profileName, props.websiteName))

const handleSlug = computed(() => {
  const base = displayName.value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '')
    .slice(0, 22)
  return base || 'brand'
})

const initials = computed(() => {
  const words = displayName.value.split(/\s+/).filter(Boolean)
  if (words.length >= 2) {
    return `${words[0]![0]}${words[1]![0]}`.toUpperCase()
  }
  return displayName.value.slice(0, 2).toUpperCase() || 'CH'
})

const sourceDomain = computed(() => {
  if (!props.sourceUrl) {
    return ''
  }
  try {
    return new URL(props.sourceUrl).hostname.replace(/^www\./, '')
  }
  catch {
    return ''
  }
})

const formattedHashtags = computed(() =>
  (props.hashtags || [])
    .map((tag) => {
      const cleaned = tag.trim()
      if (!cleaned) return ''
      return cleaned.startsWith('#') ? cleaned : `#${cleaned}`
    })
    .filter(Boolean),
)

const visibleMedia = computed(() =>
  (props.mediaItems || []).filter((item) => Boolean(item.url && item.url.trim())).slice(0, 4),
)

const extraMediaCount = computed(() => Math.max(0, (props.mediaItems || []).length - 4))

const bodyDisplayText = computed(() => {
  const parts: string[] = []
  const cap = (props.caption || '').trim()
  if (cap) {
    parts.push(cap)
  }
  const cta = (props.ctaText || '').trim()
  if (cta && !cap.toLowerCase().includes(cta.toLowerCase())) {
    parts.push(cta)
  }
  return parts.join('\n\n')
})

const mediaGridClass = computed(() => {
  const count = visibleMedia.value.length
  if (count <= 1) return 'grid-cols-1'
  return 'grid-cols-2'
})

const singleImageHeightClass = computed(() => {
  if (normalizedPlatform.value === 'instagram') {
    return props.compact ? 'max-h-64' : 'max-h-96'
  }
  if (normalizedPlatform.value === 'pinterest') {
    return props.compact ? 'max-h-72' : 'max-h-[28rem]'
  }
  return props.compact ? 'max-h-56' : 'max-h-80'
})

const platformBadge = computed(() => {
  switch (normalizedPlatform.value) {
    case 'facebook':
      return { label: 'Facebook', bg: 'bg-[#1877F2] text-white', avatar: 'bg-[#1877F2] text-white' }
    case 'twitter':
      return { label: 'X', bg: 'bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900', avatar: 'bg-slate-900 text-white dark:bg-slate-200 dark:text-slate-900' }
    case 'instagram':
      return { label: 'Instagram', bg: 'bg-gradient-to-tr from-amber-500 via-pink-600 to-purple-600 text-white', avatar: 'bg-gradient-to-tr from-amber-500 via-pink-600 to-purple-600 text-white' }
    case 'linkedin':
      return { label: 'LinkedIn', bg: 'bg-[#0A66C2] text-white', avatar: 'bg-[#0A66C2] text-white' }
    case 'threads':
      return { label: 'Threads', bg: 'bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900', avatar: 'bg-slate-900 text-white dark:bg-slate-200 dark:text-slate-900' }
    case 'pinterest':
      return { label: 'Pinterest', bg: 'bg-[#E60023] text-white', avatar: 'bg-[#E60023] text-white' }
    case 'google_business_profile':
      return { label: 'Google Business', bg: 'bg-blue-600 text-white', avatar: 'bg-blue-600 text-white' }
    default:
      return { label: props.platformDisplayName || 'Social', bg: 'bg-teal-600 text-white', avatar: 'bg-teal-600 text-white' }
  }
})
</script>

<template>
  <!-- X / TWITTER POST PREVIEW -->
  <div
    v-if="normalizedPlatform === 'twitter'"
    class="overflow-hidden rounded-xl border border-slate-200 bg-white text-slate-900 shadow-2xs dark:border-slate-700/80 dark:bg-slate-950 dark:text-slate-100"
  >
    <div class="flex gap-3 p-3.5">
      <div
        :class="['flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-xs font-bold', platformBadge.avatar]"
      >
        {{ initials }}
      </div>
      <div class="min-w-0 flex-1 space-y-2">
        <div class="flex items-start justify-between gap-2">
          <div class="flex flex-wrap items-center gap-1 text-[13px] leading-tight">
            <span class="font-bold text-slate-900 dark:text-white">{{ displayName }}</span>
            <span class="text-slate-500 dark:text-slate-400">@{{ handleSlug }}</span>
            <span class="text-slate-400">·</span>
            <span class="text-xs text-slate-500 dark:text-slate-400">{{ timestampLabel || 'Now' }}</span>
          </div>
          <span class="rounded px-1.5 py-0.5 text-[10px] font-bold tracking-tight" :class="platformBadge.bg">
            X
          </span>
        </div>

        <div class="space-y-1.5 text-[13px] leading-relaxed">
          <p v-if="bodyDisplayText" class="whitespace-pre-wrap break-words">{{ bodyDisplayText }}</p>
          <p v-if="formattedHashtags.length" class="flex flex-wrap gap-1.5 text-[#1D9BF0]">
            <span v-for="tag in formattedHashtags" :key="tag">{{ tag }}</span>
          </p>
          <p v-if="sourceUrl && visibleMedia.length === 0" class="truncate text-[#1D9BF0]">
            {{ sourceUrl }}
          </p>
        </div>

        <!-- Media Grid -->
        <div
          v-if="visibleMedia.length > 0"
          :class="['grid gap-0.5 overflow-hidden rounded-2xl border border-slate-200 dark:border-slate-800', mediaGridClass]"
        >
          <div
            v-for="(item, idx) in visibleMedia"
            :key="`${item.url}-${idx}`"
            class="relative bg-slate-100 dark:bg-slate-900"
            :class="visibleMedia.length === 3 && idx === 0 ? 'row-span-2' : ''"
          >
            <img
              v-if="!brokenUrls[item.url]"
              :src="item.url"
              :alt="item.alt || item.fileName || 'Post media'"
              class="w-full object-cover"
              :class="visibleMedia.length === 1 ? singleImageHeightClass : 'h-36'"
              @error="markBroken(item.url)"
            >
            <div
              v-else
              class="flex flex-col items-center justify-center gap-1.5 p-4 text-center text-[11px] text-slate-500"
              :class="visibleMedia.length === 1 ? 'h-40' : 'h-36'"
            >
              <ImageOff class="h-5 w-5 text-rose-500" />
              <span>Image failed to load</span>
              <UButton
                v-if="canRefreshFeaturedImage"
                type="button"
                size="xs"
                color="primary"
                variant="soft"
                :loading="refreshingImage"
                @click="emit('refresh-featured-image')"
              >
                <RefreshCw class="mr-1 h-3 w-3" />
                Re-fetch from Post
              </UButton>
            </div>
            <div
              v-if="idx === 3 && extraMediaCount > 0"
              class="absolute inset-0 flex items-center justify-center bg-black/55 text-base font-bold text-white"
            >
              +{{ extraMediaCount }}
            </div>
          </div>
        </div>

        <!-- Twitter Link Card when URL present -->
        <a
          v-if="sourceUrl && (sourceTitle || sourceDomain)"
          :href="sourceUrl"
          target="_blank"
          rel="noopener noreferrer"
          class="block overflow-hidden rounded-xl border border-slate-200 bg-slate-50/80 px-3 py-2 transition-colors hover:bg-slate-100/80 dark:border-slate-800 dark:bg-slate-900/70 dark:hover:bg-slate-900"
        >
          <p class="truncate text-[11px] text-slate-500">{{ sourceDomain }}</p>
          <p class="line-clamp-2 text-xs font-semibold text-slate-900 dark:text-slate-100">
            {{ sourceTitle || title || sourceUrl }}
          </p>
        </a>

        <!-- X Engagement Bar -->
        <div class="flex items-center justify-between pt-1 text-slate-500 dark:text-slate-400">
          <span class="inline-flex items-center gap-1 text-[11px]"><MessageCircle class="h-3.5 w-3.5" /> Reply</span>
          <span class="inline-flex items-center gap-1 text-[11px]"><Repeat2 class="h-3.5 w-3.5" /> Repost</span>
          <span class="inline-flex items-center gap-1 text-[11px]"><Heart class="h-3.5 w-3.5" /> Like</span>
          <span class="inline-flex items-center gap-1 text-[11px]"><Bookmark class="h-3.5 w-3.5" /></span>
          <span class="inline-flex items-center gap-1 text-[11px]"><Share2 class="h-3.5 w-3.5" /></span>
        </div>
      </div>
    </div>
  </div>

  <!-- INSTAGRAM POST PREVIEW -->
  <div
    v-else-if="normalizedPlatform === 'instagram'"
    class="overflow-hidden rounded-xl border border-slate-200 bg-white text-slate-900 shadow-2xs dark:border-slate-700/80 dark:bg-slate-950 dark:text-slate-100"
  >
    <div class="flex items-center justify-between px-3.5 py-2.5">
      <div class="flex items-center gap-2.5">
        <div class="rounded-full bg-gradient-to-tr from-amber-500 via-pink-600 to-purple-600 p-[2px]">
          <div class="flex h-8 w-8 items-center justify-center rounded-full bg-white text-[11px] font-bold text-slate-900 dark:bg-slate-950 dark:text-white">
            {{ initials }}
          </div>
        </div>
        <div class="leading-tight">
          <p class="text-xs font-semibold">{{ handleSlug }}</p>
          <p class="text-[10px] text-slate-500">{{ websiteName || displayName }}</p>
        </div>
      </div>
      <MoreHorizontal class="h-4 w-4 text-slate-500" />
    </div>

    <div v-if="visibleMedia.length > 0" :class="['grid gap-0.5 bg-slate-100 dark:bg-slate-900', mediaGridClass]">
      <div
        v-for="(item, idx) in visibleMedia"
        :key="`${item.url}-${idx}`"
        class="relative"
      >
        <img
          v-if="!brokenUrls[item.url]"
          :src="item.url"
          :alt="item.alt || item.fileName || 'Instagram media'"
          class="w-full object-cover"
          :class="visibleMedia.length === 1 ? singleImageHeightClass : 'h-40'"
          @error="markBroken(item.url)"
        >
        <div
          v-else
          class="flex h-44 flex-col items-center justify-center gap-1.5 p-4 text-center text-[11px] text-slate-500"
        >
          <ImageOff class="h-5 w-5 text-rose-500" />
          <span>Image failed to load</span>
          <UButton
            v-if="canRefreshFeaturedImage"
            type="button"
            size="xs"
            color="primary"
            variant="soft"
            :loading="refreshingImage"
            @click="emit('refresh-featured-image')"
          >
            <RefreshCw class="mr-1 h-3 w-3" />
            Re-fetch from Post
          </UButton>
        </div>
      </div>
    </div>
    <div
      v-else
      class="flex items-center justify-center border-y border-dashed border-slate-200 bg-slate-50/70 px-4 py-5 text-[11px] text-slate-400 dark:border-slate-800 dark:bg-slate-900/40"
    >
      No media attached (optional)
    </div>

    <div class="space-y-1.5 px-3.5 py-2.5">
      <div class="flex items-center justify-between text-slate-700 dark:text-slate-300">
        <div class="flex items-center gap-3.5">
          <Heart class="h-4 w-4" />
          <MessageCircle class="h-4 w-4" />
          <Send class="h-4 w-4" />
        </div>
        <Bookmark class="h-4 w-4" />
      </div>
      <div class="text-xs leading-relaxed">
        <span class="mr-1.5 font-semibold">{{ handleSlug }}</span>
        <span class="whitespace-pre-wrap break-words">{{ bodyDisplayText }}</span>
      </div>
      <p v-if="formattedHashtags.length" class="flex flex-wrap gap-1 text-xs text-sky-600 dark:text-sky-400">
        <span v-for="tag in formattedHashtags" :key="tag">{{ tag }}</span>
      </p>
      <p class="text-[10px] uppercase tracking-wide text-slate-400">{{ timestampLabel || 'Just now' }}</p>
    </div>
  </div>

  <!-- PINTEREST PIN PREVIEW -->
  <div
    v-else-if="normalizedPlatform === 'pinterest'"
    class="overflow-hidden rounded-2xl border border-slate-200 bg-white text-slate-900 shadow-2xs dark:border-slate-700/80 dark:bg-slate-950 dark:text-slate-100"
  >
    <div v-if="visibleMedia.length > 0" class="relative bg-slate-100 dark:bg-slate-900">
      <img
        v-if="!brokenUrls[visibleMedia[0]!.url]"
        :src="visibleMedia[0]!.url"
        :alt="visibleMedia[0]!.alt || title || 'Pin image'"
        class="w-full object-cover"
        :class="singleImageHeightClass"
        @error="markBroken(visibleMedia[0]!.url)"
      >
      <div v-else class="flex h-44 flex-col items-center justify-center gap-1.5 p-4 text-[11px] text-slate-500">
        <ImageOff class="h-5 w-5 text-rose-500" />
        <span>Pin image failed to load</span>
        <UButton
          v-if="canRefreshFeaturedImage"
          type="button"
          size="xs"
          color="primary"
          variant="soft"
          :loading="refreshingImage"
          @click="emit('refresh-featured-image')"
        >
          <RefreshCw class="mr-1 h-3 w-3" />
          Re-fetch from Post
        </UButton>
      </div>
      <span class="absolute top-3 right-3 rounded-full bg-[#E60023] px-3 py-1 text-[11px] font-semibold text-white shadow">
        Save
      </span>
    </div>
    <div class="space-y-2 p-3.5">
      <p v-if="sourceDomain" class="text-[11px] text-slate-500 underline">{{ sourceDomain }}</p>
      <h4 v-if="title || sourceTitle" class="text-sm font-bold leading-snug">
        {{ title || sourceTitle }}
      </h4>
      <p v-if="bodyDisplayText" class="whitespace-pre-wrap break-words text-xs leading-relaxed text-slate-700 dark:text-slate-300">
        {{ bodyDisplayText }}
      </p>
      <p v-if="formattedHashtags.length" class="flex flex-wrap gap-1.5 text-[11px] text-rose-600 dark:text-rose-400">
        <span v-for="tag in formattedHashtags" :key="tag">{{ tag }}</span>
      </p>
      <div class="flex items-center gap-2 pt-1">
        <div class="flex h-7 w-7 items-center justify-center rounded-full bg-[#E60023] text-[10px] font-bold text-white">
          {{ initials }}
        </div>
        <span class="text-xs font-semibold">{{ displayName }}</span>
      </div>
    </div>
  </div>

  <!-- THREADS POST PREVIEW -->
  <div
    v-else-if="normalizedPlatform === 'threads'"
    class="overflow-hidden rounded-xl border border-slate-200 bg-white text-slate-900 shadow-2xs dark:border-slate-700/80 dark:bg-slate-950 dark:text-slate-100"
  >
    <div class="flex gap-3 p-3.5">
      <div class="flex flex-col items-center">
        <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-slate-900 text-xs font-bold text-white dark:bg-slate-100 dark:text-slate-900">
          {{ initials }}
        </div>
        <div class="mt-1.5 w-0.5 flex-1 rounded bg-slate-200 dark:bg-slate-800" />
      </div>
      <div class="min-w-0 flex-1 space-y-2">
        <div class="flex items-center justify-between gap-2">
          <span class="text-xs font-semibold">{{ handleSlug }}</span>
          <span class="text-[11px] text-slate-400">{{ timestampLabel || 'Now' }}</span>
        </div>
        <p v-if="bodyDisplayText" class="whitespace-pre-wrap break-words text-[13px] leading-relaxed">
          {{ bodyDisplayText }}
        </p>
        <p v-if="formattedHashtags.length" class="flex flex-wrap gap-1.5 text-xs text-slate-500">
          <span v-for="tag in formattedHashtags" :key="tag">{{ tag }}</span>
        </p>
        <div
          v-if="visibleMedia.length > 0"
          :class="['grid gap-1 overflow-hidden rounded-xl border border-slate-200 dark:border-slate-800', mediaGridClass]"
        >
          <div v-for="(item, idx) in visibleMedia" :key="`${item.url}-${idx}`" class="bg-slate-100 dark:bg-slate-900">
            <img
              v-if="!brokenUrls[item.url]"
              :src="item.url"
              :alt="item.alt || item.fileName || 'Threads media'"
              class="w-full object-cover"
              :class="visibleMedia.length === 1 ? singleImageHeightClass : 'h-36'"
              @error="markBroken(item.url)"
            >
            <div v-else class="flex h-36 flex-col items-center justify-center gap-1.5 p-3 text-center text-[11px] text-slate-500">
              <ImageOff class="h-5 w-5 text-rose-500" />
              <span>Image failed to load</span>
              <UButton
                v-if="canRefreshFeaturedImage"
                type="button"
                size="xs"
                color="primary"
                variant="soft"
                :loading="refreshingImage"
                @click="emit('refresh-featured-image')"
              >
                <RefreshCw class="mr-1 h-3 w-3" />
                Re-fetch from Post
              </UButton>
            </div>
          </div>
        </div>
        <div class="flex items-center gap-4 pt-1 text-slate-500 dark:text-slate-400">
          <Heart class="h-4 w-4" />
          <MessageCircle class="h-4 w-4" />
          <Repeat2 class="h-4 w-4" />
          <Send class="h-4 w-4" />
        </div>
      </div>
    </div>
  </div>

  <!-- FACEBOOK / LINKEDIN / GBP / DEFAULT SOCIAL FEED PREVIEW -->
  <div
    v-else
    class="overflow-hidden rounded-xl border border-slate-200 bg-white text-slate-900 shadow-2xs dark:border-slate-700/80 dark:bg-slate-950 dark:text-slate-100"
  >
    <!-- Feed Card Header -->
    <div class="flex items-start justify-between gap-2 px-3.5 pt-3 pb-2">
      <div class="flex items-center gap-2.5">
        <div
          :class="[
            'flex h-10 w-10 shrink-0 items-center justify-center text-xs font-bold',
            normalizedPlatform === 'linkedin' ? 'rounded-md' : 'rounded-full',
            platformBadge.avatar,
          ]"
        >
          {{ initials }}
        </div>
        <div class="leading-tight">
          <div class="flex items-center gap-1.5">
            <span class="text-[13px] font-semibold text-slate-900 dark:text-white">{{ displayName }}</span>
            <span class="rounded px-1.5 py-0.5 text-[10px] font-medium" :class="platformBadge.bg">
              {{ platformBadge.label }}
            </span>
          </div>
          <p class="mt-0.5 flex items-center gap-1 text-[11px] text-slate-500 dark:text-slate-400">
            <span>{{ timestampLabel || 'Just now' }}</span>
            <span>·</span>
            <Globe class="h-3 w-3" />
          </p>
        </div>
      </div>
      <MoreHorizontal class="h-4 w-4 text-slate-400" />
    </div>

    <!-- Caption + Hashtags -->
    <div class="space-y-1.5 px-3.5 pb-2.5 text-[13px] leading-relaxed">
      <p v-if="title && normalizedPlatform === 'google_business_profile'" class="font-semibold">
        {{ title }}
      </p>
      <p v-if="bodyDisplayText" class="whitespace-pre-wrap break-words">
        {{ bodyDisplayText }}
      </p>
      <p
        v-if="formattedHashtags.length"
        :class="[
          'flex flex-wrap gap-1.5 text-xs font-medium',
          normalizedPlatform === 'linkedin' ? 'text-[#0A66C2] dark:text-sky-400' : 'text-[#1877F2] dark:text-sky-400',
        ]"
      >
        <span v-for="tag in formattedHashtags" :key="tag">{{ tag }}</span>
      </p>
    </div>

    <!-- Attached Media Grid (1 to 4 images) -->
    <div
      v-if="visibleMedia.length > 0"
      :class="['grid gap-0.5 border-y border-slate-100 bg-slate-100 dark:border-slate-800 dark:bg-slate-900', mediaGridClass]"
    >
      <div
        v-for="(item, idx) in visibleMedia"
        :key="`${item.url}-${idx}`"
        class="relative overflow-hidden bg-slate-100 dark:bg-slate-900"
        :class="visibleMedia.length === 3 && idx === 0 ? 'row-span-2' : ''"
      >
        <img
          v-if="!brokenUrls[item.url]"
          :src="item.url"
          :alt="item.alt || item.fileName || 'Post attachment'"
          class="w-full object-cover"
          :class="visibleMedia.length === 1 ? singleImageHeightClass : 'h-40'"
          @error="markBroken(item.url)"
        >
        <div
          v-else
          class="flex flex-col items-center justify-center gap-1.5 p-4 text-center text-[11px] text-slate-500"
          :class="visibleMedia.length === 1 ? 'h-44' : 'h-40'"
        >
          <ImageOff class="h-5 w-5 text-rose-500" />
          <span class="font-medium text-slate-700 dark:text-slate-300">Featured image failed to load</span>
          <span class="max-w-xs truncate font-mono text-[10px] text-slate-400">{{ item.url }}</span>
          <UButton
            v-if="canRefreshFeaturedImage"
            type="button"
            size="xs"
            color="primary"
            variant="soft"
            :loading="refreshingImage"
            @click="emit('refresh-featured-image')"
          >
            <RefreshCw class="mr-1 h-3 w-3" />
            Re-fetch from Post
          </UButton>
        </div>
        <div
          v-if="idx === 3 && extraMediaCount > 0"
          class="absolute inset-0 flex items-center justify-center bg-black/55 text-lg font-bold text-white"
        >
          +{{ extraMediaCount }}
        </div>
      </div>
    </div>

    <!-- Facebook / LinkedIn Link Preview Strip -->
    <a
      v-if="sourceUrl"
      :href="sourceUrl"
      target="_blank"
      rel="noopener noreferrer"
      class="flex items-center justify-between gap-3 border-b border-slate-200 bg-slate-50 px-3.5 py-2.5 transition-colors hover:bg-slate-100 dark:border-slate-800 dark:bg-slate-900/70 dark:hover:bg-slate-900"
    >
      <div class="min-w-0 flex-1">
        <p class="truncate text-[10px] font-semibold uppercase tracking-wide text-slate-500">
          {{ sourceDomain || 'Link' }}
        </p>
        <p class="line-clamp-1 text-xs font-semibold text-slate-900 dark:text-slate-100">
          {{ sourceTitle || title || sourceUrl }}
        </p>
      </div>
      <span class="shrink-0 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200">
        {{ ctaText ? ctaText.slice(0, 18) : 'Learn More' }}
      </span>
    </a>

    <!-- Engagement Action Bar -->
    <div class="grid grid-cols-3 divide-x divide-slate-100 px-2 py-2 text-center text-[11px] font-medium text-slate-500 dark:divide-slate-800 dark:text-slate-400">
      <span class="inline-flex items-center justify-center gap-1.5">
        <ThumbsUp class="h-3.5 w-3.5" />
        Like
      </span>
      <span class="inline-flex items-center justify-center gap-1.5">
        <MessageCircle class="h-3.5 w-3.5" />
        Comment
      </span>
      <span class="inline-flex items-center justify-center gap-1.5">
        <Share2 class="h-3.5 w-3.5" />
        Share
      </span>
    </div>
  </div>
</template>
