<script setup lang="ts">
import { Pencil, Plus, Search, Trash2, Upload } from 'lucide-vue-next'
import type { PaginationMeta } from '~/types/api'
import { extractErrorMessage } from '~/utils/format'

interface BannedWord {
  id: number
  phrase: string
  enabled: boolean
}

const endpoint = '/api/v1/settings/banned-words'
const pageSize = 50
const { request } = useApiClient()
const toast = useToast()
const entries = ref<BannedWord[]>([])
const pagination = ref<PaginationMeta>({ page: 1, page_size: pageSize, total_items: 0, total_pages: 0 })
const search = ref('')
const loading = ref(true)
const listError = ref('')
const actionError = ref('')
const busy = ref(false)
const entryModal = ref(false)
const importModal = ref(false)
const deleteModal = ref(false)
const editingId = ref<number | null>(null)
const deletingEntry = ref<BannedWord | null>(null)
const phrase = ref('')
const enabled = ref(true)
const importText = ref('')
let listVersion = 0

async function loadEntries(page = 1) {
  const version = ++listVersion
  loading.value = true
  listError.value = ''
  try {
    const response = await request<{ items: BannedWord[]; meta: PaginationMeta }>(endpoint, {
      query: { search: search.value.trim() || undefined, page, page_size: pageSize },
    })
    if (version === listVersion) {
      entries.value = response.items
      pagination.value = response.meta
    }
  }
  catch (error) {
    if (version === listVersion) listError.value = extractErrorMessage(error, 'Could not load banned words and phrases.')
  }
  finally {
    if (version === listVersion) loading.value = false
  }
}

watch(search, (_value, _oldValue, onCleanup) => {
  listVersion++
  loading.value = true
  const timer = setTimeout(() => void loadEntries(), 250)
  onCleanup(() => clearTimeout(timer))
})

function openEntry(entry?: BannedWord) {
  actionError.value = ''
  editingId.value = entry?.id ?? null
  phrase.value = entry?.phrase ?? ''
  enabled.value = entry?.enabled ?? true
  entryModal.value = true
}

function openImport() {
  actionError.value = ''
  importText.value = ''
  importModal.value = true
}

function openDelete(entry: BannedWord) {
  actionError.value = ''
  deletingEntry.value = entry
  deleteModal.value = true
}

async function saveEntry() {
  if (!phrase.value.trim() || busy.value) return
  busy.value = true
  actionError.value = ''
  const id = editingId.value
  try {
    await request(id === null ? endpoint : `${endpoint}/${id}`, {
      method: id === null ? 'POST' : 'PATCH',
      body: { phrase: phrase.value.trim(), enabled: enabled.value },
    })
    entryModal.value = false
    toast.add({ title: id === null ? 'Entry added' : 'Entry updated', color: 'success' })
    await loadEntries(id === null ? 1 : pagination.value.page)
  }
  catch (error) {
    actionError.value = extractErrorMessage(error, 'Could not save this entry.')
  }
  finally {
    busy.value = false
  }
}

async function toggleEntry(entry: BannedWord, nextEnabled: boolean) {
  if (busy.value) return
  busy.value = true
  try {
    const updated = await request<BannedWord>(`${endpoint}/${entry.id}`, {
      method: 'PATCH', body: { enabled: nextEnabled },
    })
    entries.value = entries.value.map(item => item.id === updated.id ? updated : item)
  }
  catch (error) {
    toast.add({ title: 'Could not update entry', description: extractErrorMessage(error, 'Try again.'), color: 'error' })
  }
  finally {
    busy.value = false
  }
}

async function importEntries() {
  if (!importText.value.trim() || busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    const result = await request<{ added: number; skipped: number }>(`${endpoint}/import`, {
      method: 'POST', body: { text: importText.value },
    })
    importModal.value = false
    toast.add({
      title: 'Import complete',
      description: `${result.added} added. ${result.skipped} skipped.`,
      color: 'success',
    })
    await loadEntries()
  }
  catch (error) {
    actionError.value = extractErrorMessage(error, 'Could not import these entries.')
  }
  finally {
    busy.value = false
  }
}

async function deleteEntry() {
  if (!deletingEntry.value || busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    await request(`${endpoint}/${deletingEntry.value.id}`, { method: 'DELETE' })
    deleteModal.value = false
    toast.add({ title: 'Entry deleted', color: 'success' })
    const page = pagination.value.page
    await loadEntries(entries.value.length === 1 ? Math.max(1, page - 1) : page)
  }
  catch (error) {
    actionError.value = extractErrorMessage(error, 'Could not delete this entry.')
  }
  finally {
    busy.value = false
  }
}

onMounted(() => void loadEntries())
</script>

<template>
  <section
    aria-labelledby="banned-words-heading"
    class="rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900"
  >
    <div class="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-3.5 dark:border-slate-800">
      <div>
        <h2 id="banned-words-heading" class="text-sm font-semibold">Banned Words &amp; Phrases</h2>
        <p class="mt-0.5 text-xs text-muted">Enabled entries apply to AI-generated articles and social captions across all websites.</p>
      </div>
      <div class="flex flex-wrap gap-2">
        <UButton color="neutral" variant="outline" size="xs" :disabled="busy" @click="openImport">
          <Upload class="mr-1 h-3.5 w-3.5" /> Bulk import
        </UButton>
        <UButton size="xs" :disabled="busy" @click="openEntry()">
          <Plus class="mr-1 h-3.5 w-3.5" /> Add entry
        </UButton>
      </div>
    </div>

    <div class="px-5 py-3">
      <UInput v-model="search" type="search" aria-label="Search banned words and phrases" placeholder="Search words and phrases" size="sm">
        <template #leading><Search class="h-4 w-4" /></template>
      </UInput>
    </div>
    <div v-if="listError" class="space-y-2 px-5 pb-4">
      <UAlert color="error" :description="listError" />
      <UButton color="neutral" variant="outline" size="xs" @click="loadEntries()">Reload list</UButton>
    </div>
    <p v-else-if="loading" class="px-5 pb-4 text-sm text-muted" role="status">Loading entries…</p>
    <p v-else-if="!entries.length" class="px-5 pb-4 text-sm text-muted" role="status">
      {{ search.trim() ? 'No entries match your search.' : 'No banned words or phrases added.' }}
    </p>
    <div v-else class="overflow-x-auto">
      <table class="w-full divide-y divide-slate-200 text-left text-xs dark:divide-slate-800">
        <thead class="bg-slate-50 text-muted dark:bg-slate-950/60">
          <tr>
            <th scope="col" class="px-5 py-2.5 font-medium">Word or phrase</th>
            <th scope="col" class="w-24 px-4 py-2.5 font-medium">Enabled</th>
            <th scope="col" class="w-28 px-5 py-2.5 text-right font-medium">Actions</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100 dark:divide-slate-800/80">
          <tr v-for="entry in entries" :key="entry.id">
            <th scope="row" class="break-words px-5 py-2.5 text-left font-medium [overflow-wrap:anywhere]">{{ entry.phrase }}</th>
            <td class="px-4 py-2.5">
              <USwitch :model-value="entry.enabled" :aria-label="`Apply ${entry.phrase}`" :disabled="busy" @update:model-value="toggleEntry(entry, $event)" />
            </td>
            <td class="px-5 py-2.5">
              <div class="flex justify-end gap-1.5">
                <UButton color="neutral" variant="ghost" size="xs" :aria-label="`Edit ${entry.phrase}`" :disabled="busy" @click="openEntry(entry)">
                  <Pencil class="h-3.5 w-3.5" />
                </UButton>
                <UButton color="error" variant="ghost" size="xs" :aria-label="`Delete ${entry.phrase}`" :disabled="busy" @click="openDelete(entry)">
                  <Trash2 class="h-3.5 w-3.5" />
                </UButton>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="!loading && !listError && pagination.total_pages > 1" class="flex flex-wrap justify-end border-t border-slate-200 px-5 py-3 dark:border-slate-800">
      <UPagination :page="pagination.page" :total="pagination.total_items" :items-per-page="pageSize" size="sm" @update:page="loadEntries" />
    </div>
  </section>

  <UModal v-model:open="entryModal" :title="editingId === null ? 'Add banned word or phrase' : 'Edit banned word or phrase'" :dismissible="!busy" :close="!busy">
    <template #body>
      <form id="banned-word-entry-form" class="space-y-4" @submit.prevent="saveEntry">
        <UAlert v-if="actionError" color="error" :description="actionError" />
        <label class="block space-y-1.5 text-sm">
          <span>Word or phrase</span>
          <UInput v-model="phrase" maxlength="255" class="w-full" required autofocus :disabled="busy" />
        </label>
        <USwitch v-model="enabled" label="Enabled" :disabled="busy" />
      </form>
    </template>
    <template #footer>
      <UButton color="neutral" variant="outline" :disabled="busy" @click="entryModal = false">Cancel</UButton>
      <UButton type="submit" form="banned-word-entry-form" :disabled="!phrase.trim()" :loading="busy">Save entry</UButton>
    </template>
  </UModal>
  <UModal v-model:open="importModal" title="Bulk import banned words and phrases" :dismissible="!busy" :close="!busy">
    <template #body>
      <form id="banned-word-import-form" class="space-y-3" @submit.prevent="importEntries">
        <UAlert v-if="actionError" color="error" :description="actionError" />
        <label class="block space-y-1.5 text-sm">
          <span>One word or phrase per line</span>
          <UTextarea v-model="importText" :rows="7" maxlength="250000" class="w-full" required autofocus :disabled="busy" />
        </label>
        <p class="text-xs text-muted">New entries are enabled. Existing entries keep their current status.</p>
      </form>
    </template>
    <template #footer>
      <UButton color="neutral" variant="outline" :disabled="busy" @click="importModal = false">Cancel</UButton>
      <UButton type="submit" form="banned-word-import-form" :disabled="!importText.trim()" :loading="busy">Import entries</UButton>
    </template>
  </UModal>
  <UModal v-model:open="deleteModal" title="Delete banned word or phrase" :dismissible="!busy" :close="!busy">
    <template #body>
      <UAlert v-if="actionError" color="error" :description="actionError" class="mb-3" />
      <p class="break-words text-sm">Remove <strong>{{ deletingEntry?.phrase }}</strong> from the banned words list?</p>
    </template>
    <template #footer>
      <UButton color="neutral" variant="outline" :disabled="busy" @click="deleteModal = false">Cancel</UButton>
      <UButton color="error" :loading="busy" @click="deleteEntry">Delete entry</UButton>
    </template>
  </UModal>
</template>
