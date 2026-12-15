<script setup lang="ts">
import { extractErrorMessage } from '~/utils/format'

interface LinkCandidate {
  website_content_id: number
  url: string
  title: string | null
  content_type: string
}

interface SelectedLink {
  url: string
  content_type: string
  anchor_text: string
  placement?: string | null
  reason?: string | null
}

interface LinkSetup {
  candidates: LinkCandidate[]
  links: SelectedLink[]
  page_ids: number[]
  blog_ids: number[]
  homepage_url: string | null
  required_link_count?: number
}

const props = defineProps<{
  articleId: number
  websiteId: number
  disabled: boolean
  saveDisabled: boolean
  canReplace: boolean
  generationActive: boolean
}>()
const emit = defineEmits<{
  insert: [link: { target_url: string; anchor_text: string }]
  saved: []
  saving: [saving: boolean]
}>()
const { request } = useApiClient()
const open = ref(false)
const loading = ref(false)
const saving = ref(false)
const errorMessage = ref('')
const savedMessage = ref('')
const setup = ref<LinkSetup | null>(null)
const pages = ref<number[]>([])
const blogs = ref<number[]>([])
const endpoint = computed(() => `/api/v1/editorial/websites/${props.websiteId}/articles/${props.articleId}/generation-links`)
const candidates = computed(() => setup.value?.candidates ?? [])

const totalAdditionalSelected = computed(() => pages.value.length + blogs.value.length)
const requiredAdditional = computed(() => setup.value?.required_link_count ?? 2)
const strictCoverage = computed(() => requiredAdditional.value === 4)

function linkOptions(options: LinkCandidate[], selected: number[]) {
  return options.map(candidate => ({
    label: candidate.title || candidate.url,
    description: candidate.url,
    value: candidate.website_content_id,
    disabled: (totalAdditionalSelected.value >= requiredAdditional.value
      || (strictCoverage.value && selected.length >= 2))
      && !selected.includes(candidate.website_content_id),
  }))
}

const pageOptions = computed(() => linkOptions(
  candidates.value.filter(candidate => ['page', 'game_page'].includes(candidate.content_type)),
  pages.value,
))
const blogOptions = computed(() => linkOptions(
  candidates.value.filter(candidate => candidate.content_type === 'blog_post'),
  blogs.value,
))
const canSave = computed(() => {
  const ids = [...pages.value, ...blogs.value]
  const urls = ids.map(id => candidates.value.find(candidate => candidate.website_content_id === id)?.url)
  const meetsCount = strictCoverage.value
    ? pages.value.length === 2 && blogs.value.length === 2
    : ids.length >= 1 && ids.length <= requiredAdditional.value
  return meetsCount
    && urls.every(Boolean) && new Set(urls).size === ids.length
    && Boolean(setup.value?.homepage_url) && !urls.includes(setup.value?.homepage_url ?? '')
})

function applySetup(value: LinkSetup) {
  setup.value = value
  const available = new Set(value.candidates.map(candidate => candidate.website_content_id))
  pages.value = value.page_ids.filter(id => available.has(id))
  blogs.value = value.blog_ids.filter(id => available.has(id))
}

async function loadLinks() {
  loading.value = true
  errorMessage.value = ''
  savedMessage.value = ''
  try {
    applySetup(await request<LinkSetup>(endpoint.value))
  }
  catch (error) {
    errorMessage.value = extractErrorMessage(error, 'Could not load eligible internal links.')
  }
  finally {
    loading.value = false
  }
}

async function saveLinks() {
  if (!canSave.value || props.disabled || props.saveDisabled || saving.value) return
  saving.value = true
  emit('saving', true)
  errorMessage.value = ''
  savedMessage.value = ''
  try {
    applySetup(await request<LinkSetup>(endpoint.value, {
      method: 'PUT',
      body: { page_ids: pages.value, blog_ids: blogs.value },
    }))
    savedMessage.value = 'Replacement links saved for the next generation or correction.'
    emit('saved')
  }
  catch (error) {
    errorMessage.value = extractErrorMessage(error, 'Could not save the replacement links.')
  }
  finally {
    saving.value = false
    emit('saving', false)
  }
}

watch(open, (visible) => {
  if (visible && !setup.value && !loading.value) void loadLinks()
})

watch(() => props.generationActive, (active) => {
  if (!active && open.value && !loading.value) void loadLinks()
})
</script>

<template>
  <section class="space-y-3 rounded-md border border-slate-200 p-4 dark:border-slate-800">
    <div class="flex items-center justify-between gap-3">
      <h3 class="text-sm font-medium">Internal links</h3>
      <UButton
        size="xs"
        color="neutral"
        variant="outline"
        :aria-expanded="open"
        @click="open = !open"
      >
        {{ open ? 'Hide links' : 'Review links' }}
      </UButton>
    </div>
    <div v-if="open" class="space-y-3">
      <p v-if="loading" class="text-sm text-muted" role="status">Loading Content Library links…</p>
      <UAlert v-if="errorMessage" color="error" :description="errorMessage" />
      <UButton v-if="errorMessage && !setup && !loading" color="neutral" variant="outline" size="xs" @click="loadLinks">
        Reload links
      </UButton>
      <template v-if="setup">
        <p class="break-all text-sm">
          Homepage
          <a
            v-if="setup.homepage_url"
            :href="setup.homepage_url"
            target="_blank"
            rel="noopener noreferrer"
            class="ml-2 underline"
          >{{ setup.homepage_url }}</a>
          <span v-else class="ml-2 text-muted">Unavailable</span>
        </p>
        <ul v-if="setup.links.length" class="space-y-2 text-xs">
          <li v-for="link in setup.links" :key="link.url" class="space-y-0.5">
            <div class="flex flex-wrap items-center gap-2">
              <a :href="link.url" target="_blank" rel="noopener noreferrer" class="underline">{{ link.anchor_text }}</a>
              <span v-if="link.placement" class="text-muted">{{ link.placement }}</span>
              <UButton
                size="xs"
                color="neutral"
                variant="ghost"
                :disabled="disabled"
                @click="emit('insert', { target_url: link.url, anchor_text: link.anchor_text })"
              >Insert link</UButton>
            </div>
            <p v-if="link.reason" class="text-muted">{{ link.reason }}</p>
          </li>
        </ul>
        <form v-if="canReplace" class="space-y-3" @submit.prevent="saveLinks">
          <p v-if="strictCoverage" class="text-sm text-muted">Choose two pages or game pages and two blog posts in addition to the homepage.</p>
          <p v-else class="text-sm text-muted">Choose one or two relevant pages or blog posts. The homepage is the first of 2–3 internal links.</p>
          <div class="grid gap-3 md:grid-cols-2">
            <div class="min-w-0 space-y-1">
              <label for="blog-generation-pages" class="block text-sm">Pages and game pages ({{ pages.length }} selected · {{ totalAdditionalSelected + 1 }}/{{ requiredAdditional + 1 }} total)</label>
              <USelectMenu
                id="blog-generation-pages"
                v-model="pages"
                :items="pageOptions"
                :filter-fields="['label', 'description']"
                value-key="value"
                placeholder="Choose pages"
                class="w-full"
                multiple
                :virtualize="pageOptions.length > 100"
                :disabled="loading || saving || disabled"
              />
            </div>
            <div class="min-w-0 space-y-1">
              <label for="blog-generation-posts" class="block text-sm">Existing blog posts ({{ blogs.length }} selected)</label>
              <USelectMenu
                id="blog-generation-posts"
                v-model="blogs"
                :items="blogOptions"
                :filter-fields="['label', 'description']"
                value-key="value"
                placeholder="Choose blog posts"
                class="w-full"
                multiple
                :virtualize="blogOptions.length > 100"
                :disabled="loading || saving || disabled"
              />
            </div>
          </div>
          <p v-if="!candidates.length" class="text-sm text-muted">
            Scan eligible pages and published blogs into the Content Library to supply the required links.
          </p>
          <UButton type="submit" size="sm" color="neutral" variant="outline" :disabled="disabled || saveDisabled || loading || !canSave" :loading="saving">
            Save replacement links
          </UButton>
          <p v-if="savedMessage" class="text-sm text-muted" role="status">{{ savedMessage }}</p>
        </form>
      </template>
    </div>
  </section>
</template>
