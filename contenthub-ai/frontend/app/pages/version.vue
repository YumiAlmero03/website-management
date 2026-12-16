<script setup lang="ts">
import { CheckCircle2, Copy, GitCommitHorizontal, RefreshCw, Server, TriangleAlert, Globe } from 'lucide-vue-next'
import { extractErrorMessage, formatDateTime } from '~/utils/format'

interface AppVersionResponse {
  app_name: string
  version: string
  environment: string
  timezone: string
  git_commit: string | null
  git_commit_short: string | null
  git_branch: string | null
  git_commit_message: string | null
  git_commit_date: string | null
  build_time: string | null
  started_at: string
  uptime_seconds: number
  alembic_revision: string | null
  server_time: string
}

const api = useApiClient()
const toast = useToast()
const runtimeConfig = useRuntimeConfig()

const backend = ref<AppVersionResponse | null>(null)
const loading = ref(true)
const error = ref('')
const lastCheckedAt = ref<string | null>(null)
const pageLoadedAt = new Date().toISOString()

const frontend = computed(() => {
  const pub = runtimeConfig.public
  const commit = String(pub.appGitCommit || '').trim() || null
  return {
    version: String(pub.appVersion || '0.1.0'),
    git_commit: commit,
    git_commit_short: commit ? commit.slice(0, 7) : null,
    git_branch: String(pub.appGitBranch || '').trim() || null,
    git_commit_message: String(pub.appGitCommitMessage || '').trim() || null,
    git_commit_date: String(pub.appGitCommitDate || '').trim() || null,
    build_time: String(pub.appBuildTime || '').trim() || null,
  }
})

const syncState = computed<'in_sync' | 'mismatch' | 'unknown'>(() => {
  const bCommit = backend.value?.git_commit?.trim() || ''
  const fCommit = frontend.value.git_commit?.trim() || ''
  if (!bCommit || !fCommit) return 'unknown'
  return bCommit === fCommit ? 'in_sync' : 'mismatch'
})

function formatUptime(totalSeconds: number | undefined): string {
  if (totalSeconds === undefined || totalSeconds === null) return '—'
  const secs = Math.max(0, Math.floor(totalSeconds))
  const days = Math.floor(secs / 86400)
  const hours = Math.floor((secs % 86400) / 3600)
  const mins = Math.floor((secs % 3600) / 60)
  const rem = secs % 60
  const parts: string[] = []
  if (days) parts.push(`${days}d`)
  if (hours) parts.push(`${hours}h`)
  if (mins) parts.push(`${mins}m`)
  parts.push(`${rem}s`)
  return parts.join(' ')
}

async function copyCommit(value: string | null) {
  if (!value) return
  try {
    await navigator.clipboard.writeText(value)
    toast.add({ title: 'Commit SHA copied', color: 'success' })
  }
  catch {
    toast.add({ title: 'Could not copy commit SHA', color: 'error' })
  }
}

async function loadVersion() {
  loading.value = true
  error.value = ''
  try {
    backend.value = await api.request<AppVersionResponse>('/api/v1/health/version')
    lastCheckedAt.value = new Date().toISOString()
  }
  catch (err) {
    error.value = extractErrorMessage(err, 'Could not fetch backend version info.')
  }
  finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadVersion()
})
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="flex items-center gap-2 text-xl font-semibold text-slate-900 dark:text-slate-100">
          <GitCommitHorizontal class="h-5 w-5 text-teal-600" />
          Deployment Version
        </h1>
        <p class="mt-1 text-sm text-slate-600 dark:text-slate-400">
          Check the active commit, build timestamp, uptime, and database revision running in both containers.
        </p>
      </div>
      <div class="flex items-center gap-3">
        <span v-if="lastCheckedAt" class="text-xs text-slate-500 dark:text-slate-400">
          Checked {{ formatDateTime(lastCheckedAt) }}
        </span>
        <UButton
          color="neutral"
          variant="outline"
          size="sm"
          :loading="loading"
          @click="loadVersion"
        >
          <RefreshCw class="h-4 w-4" />
          Refresh
        </UButton>
      </div>
    </div>

    <UAlert v-if="error" color="error" variant="soft" :description="error" />

    <div
      v-if="backend"
      :class="[
        'flex items-center gap-3 rounded-lg border px-4 py-3 text-sm',
        syncState === 'in_sync'
          ? 'border-emerald-200 bg-emerald-50 text-emerald-900 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-200'
          : syncState === 'mismatch'
            ? 'border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200'
            : 'border-slate-200 bg-white text-slate-700 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300',
      ]"
    >
      <CheckCircle2 v-if="syncState === 'in_sync'" class="h-5 w-5 shrink-0 text-emerald-600 dark:text-emerald-400" />
      <TriangleAlert v-else-if="syncState === 'mismatch'" class="h-5 w-5 shrink-0 text-amber-600 dark:text-amber-400" />
      <GitCommitHorizontal v-else class="h-5 w-5 shrink-0 text-slate-500" />
      <div class="min-w-0">
        <p v-if="syncState === 'in_sync'" class="font-medium">
          Frontend and Backend are in sync on commit <span class="font-mono">{{ backend.git_commit_short }}</span>.
        </p>
        <p v-else-if="syncState === 'mismatch'" class="font-medium">
          Frontend (<span class="font-mono">{{ frontend.git_commit_short }}</span>) and Backend (<span class="font-mono">{{ backend.git_commit_short }}</span>) are running different commits. Rebuild both <code class="font-mono">api</code> and <code class="font-mono">web</code> containers to sync.
        </p>
        <p v-else class="font-medium">
          Commit metadata is not injected in one or both container builds yet. Run <code class="font-mono">deploy.sh</code> or pass <code class="font-mono">APP_GIT_COMMIT</code> / <code class="font-mono">APP_BUILD_TIME</code> during build.
        </p>
      </div>
    </div>

    <div class="grid gap-4 lg:grid-cols-2">
      <!-- Backend card -->
      <section class="rounded-lg border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
        <div class="mb-4 flex items-center justify-between gap-2">
          <h2 class="flex items-center gap-2 text-base font-semibold text-slate-900 dark:text-slate-100">
            <Server class="h-4 w-4 text-teal-600" />
            Backend API
          </h2>
          <UBadge v-if="backend" color="success" variant="soft" size="sm">
            v{{ backend.version }} · {{ backend.environment }}
          </UBadge>
        </div>

        <dl v-if="backend" class="divide-y divide-slate-100 text-sm dark:divide-slate-800">
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Git Commit</dt>
            <dd class="flex items-center gap-1.5 font-mono text-slate-900 dark:text-slate-100">
              <span>{{ backend.git_commit_short || 'Not set' }}</span>
              <button
                v-if="backend.git_commit"
                type="button"
                class="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                :title="backend.git_commit"
                aria-label="Copy backend commit SHA"
                @click="copyCommit(backend.git_commit)"
              >
                <Copy class="h-3.5 w-3.5" />
              </button>
            </dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Git Branch</dt>
            <dd class="font-mono text-slate-900 dark:text-slate-100">{{ backend.git_branch || '—' }}</dd>
          </div>
          <div class="flex items-start justify-between gap-3 py-2.5">
            <dt class="shrink-0 text-slate-500 dark:text-slate-400">Commit Message</dt>
            <dd class="text-right text-slate-900 dark:text-slate-100">{{ backend.git_commit_message || '—' }}</dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Commit Date</dt>
            <dd class="text-slate-900 dark:text-slate-100">
              {{ backend.git_commit_date ? formatDateTime(backend.git_commit_date) : '—' }}
            </dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Image Build Time</dt>
            <dd class="text-slate-900 dark:text-slate-100">
              {{ backend.build_time ? formatDateTime(backend.build_time) : '—' }}
            </dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">API Started At</dt>
            <dd class="text-slate-900 dark:text-slate-100">{{ formatDateTime(backend.started_at) }}</dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">API Uptime</dt>
            <dd class="font-mono text-slate-900 dark:text-slate-100">{{ formatUptime(backend.uptime_seconds) }}</dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">DB Migration (Alembic)</dt>
            <dd class="font-mono text-slate-900 dark:text-slate-100">{{ backend.alembic_revision || '—' }}</dd>
          </div>
        </dl>
        <p v-else-if="loading" class="text-sm text-slate-500">Loading backend version…</p>
      </section>

      <!-- Frontend card -->
      <section class="rounded-lg border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
        <div class="mb-4 flex items-center justify-between gap-2">
          <h2 class="flex items-center gap-2 text-base font-semibold text-slate-900 dark:text-slate-100">
            <Globe class="h-4 w-4 text-teal-600" />
            Frontend Web
          </h2>
          <UBadge color="neutral" variant="soft" size="sm">
            v{{ frontend.version }}
          </UBadge>
        </div>

        <dl class="divide-y divide-slate-100 text-sm dark:divide-slate-800">
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Git Commit</dt>
            <dd class="flex items-center gap-1.5 font-mono text-slate-900 dark:text-slate-100">
              <span>{{ frontend.git_commit_short || 'Not set' }}</span>
              <button
                v-if="frontend.git_commit"
                type="button"
                class="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800 dark:hover:text-slate-200"
                :title="frontend.git_commit"
                aria-label="Copy frontend commit SHA"
                @click="copyCommit(frontend.git_commit)"
              >
                <Copy class="h-3.5 w-3.5" />
              </button>
            </dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Git Branch</dt>
            <dd class="font-mono text-slate-900 dark:text-slate-100">{{ frontend.git_branch || '—' }}</dd>
          </div>
          <div class="flex items-start justify-between gap-3 py-2.5">
            <dt class="shrink-0 text-slate-500 dark:text-slate-400">Commit Message</dt>
            <dd class="text-right text-slate-900 dark:text-slate-100">{{ frontend.git_commit_message || '—' }}</dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Commit Date</dt>
            <dd class="text-slate-900 dark:text-slate-100">
              {{ frontend.git_commit_date ? formatDateTime(frontend.git_commit_date) : '—' }}
            </dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Image Build Time</dt>
            <dd class="text-slate-900 dark:text-slate-100">
              {{ frontend.build_time ? formatDateTime(frontend.build_time) : '—' }}
            </dd>
          </div>
          <div class="flex items-center justify-between gap-3 py-2.5">
            <dt class="text-slate-500 dark:text-slate-400">Page Loaded At</dt>
            <dd class="text-slate-900 dark:text-slate-100">{{ formatDateTime(pageLoadedAt) }}</dd>
          </div>
        </dl>
      </section>
    </div>
  </div>
</template>
