<script setup lang="ts">
import { DateTime, IANAZone } from 'luxon'
import type { AutomationJob } from '~/types/automation'
import type { ContentSource, ContentSourceItem, SportsScheduleItem, SportsStatus } from '~/types/contentSources'
import { extractErrorMessage, formatDateTime, humanizeCategory } from '~/utils/format'
import { matchStartManila } from '~/utils/contentSources'
import { publicHttpLink } from '~/utils/mediums'
import { formatUtcForLocalInput, localInputToUtcIso } from '~/utils/ai'

const props = defineProps<{ source: ContentSource | null; job?: AutomationJob }>()
const open = defineModel<boolean>('open', { required: true })
const api = useContentSourcesApi()
const tab = ref<'references' | 'sports'>('references')
const items = ref<ContentSourceItem[]>([])
const matches = ref<SportsScheduleItem[]>([])
const matchRows = computed(() => matches.value.map(match => ({ match, start: matchStartManila(match) })))
const jsonId = ref<number | null>(null)
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const referenceOpen = ref(false)
const referenceError = ref('')
const reference = ref({ title: '', url: '', text: '', published: '', originalId: '' })
const matchOpen = ref(false)
const matchEditing = ref(false)
const matchError = ref('')
const sportsStatuses: SportsStatus[] = ['scheduled', 'rescheduled', 'postponed', 'cancelled', 'completed', 'live', 'unknown']
const fixture = reactive({ key: '', url: '', sport: '', league: '', teamA: '', teamB: '',
  start: '', zone: '', venue: '', status: 'unknown' as SportsStatus,
})
let version = 0

function startMatch(match?: SportsScheduleItem) {
  const zone = match?.source_timezone && IANAZone.isValidZone(match.source_timezone)
    ? match.source_timezone
    : 'Asia/Manila'
  Object.assign(fixture, {
    key: match?.original_id ?? '', url: match?.source_url ?? props.source?.source_url ?? '',
    sport: match?.sport ?? '', league: match?.league ?? '', teamA: match?.team_a ?? '',
    teamB: match?.team_b ?? '', start: match?.starts_at ? formatUtcForLocalInput(match.starts_at, zone) : '',
    zone, venue: match?.venue ?? '', status: match?.status ?? 'unknown',
  })
  matchError.value = ''
  matchEditing.value = Boolean(match)
  matchOpen.value = true
}

async function saveMatch() {
  if (!props.source || saving.value) return
  const zone = fixture.zone.trim()
  const scheduled = fixture.start ? DateTime.fromISO(fixture.start, { zone: zone || 'Asia/Manila' }) : null
  if (scheduled && !scheduled.isValid) {
    matchError.value = 'Enter a valid time and IANA timezone, such as Asia/Manila.'
    return
  }
  saving.value = true
  matchError.value = ''
  try {
    await api.addMatch(props.source.id, {
      source_url: fixture.url.trim(), original_id: fixture.key.trim(), sport: fixture.sport.trim(),
      league: fixture.league.trim(), team_a: fixture.teamA.trim(), team_b: fixture.teamB.trim(),
      starts_at: scheduled?.toISO() ?? null, source_timezone: zone || null,
      status: fixture.status, venue: fixture.venue.trim() || null,
    })
    matchOpen.value = false
    await load()
  }
  catch (err) {
    matchError.value = extractErrorMessage(err, 'Could not save this fixture.')
  }
  finally {
    saving.value = false
  }
}

async function load() {
  const source = props.source
  if (!open.value || !source) return
  const current = ++version
  loading.value = true
  error.value = ''
  try {
    if (tab.value === 'sports') {
      const response = await api.sports(source.id)
      if (version === current) matches.value = response
    }
    else {
      const response = await api.items(source.id)
      if (version === current) items.value = response
    }
  }
  catch (err) {
    if (version === current) error.value = extractErrorMessage(err, 'Could not load the source records.')
  }
  finally {
    if (version === current) loading.value = false
  }
}

watch(() => [open.value, props.source?.id] as const, ([visible]) => {
  version++
  if (!visible) return
  items.value = []
  matches.value = []
  jsonId.value = null
  referenceOpen.value = false
  matchOpen.value = false
  const initial = props.source?.source_type === 'sports_schedule' ? 'sports' : 'references'
  if (tab.value === initial) void load()
  else tab.value = initial
})

watch(() => props.source, (source, previous) => {
  if (source && source.id === previous?.id) void load()
})

watch(tab, () => {
  jsonId.value = null
  void load()
})

function startReference() {
  reference.value = { title: '', url: props.source?.source_url ?? '', text: '', published: '', originalId: '' }
  referenceError.value = ''
  referenceOpen.value = true
}

async function addReference() {
  if (!props.source) return
  const published = reference.value.published
    ? localInputToUtcIso(reference.value.published, 'Asia/Manila')
    : null
  if (reference.value.published && !published) {
    referenceError.value = 'Enter a valid publication date and time.'
    return
  }
  saving.value = true
  referenceError.value = ''
  try {
    await api.addReference(props.source.id, {
      title: reference.value.title.trim(),
      source_url: reference.value.url.trim(),
      original_id: reference.value.originalId.trim() || null,
      extracted_text: reference.value.text.trim(),
      published_at: published,
    })
    referenceOpen.value = false
    await load()
  }
  catch (err) {
    referenceError.value = extractErrorMessage(err, 'Could not save the reference.')
  }
  finally {
    saving.value = false
  }
}
</script>

<template>
  <UModal v-model:open="open" :title="source ? `Source records · ${source.name}` : 'Source records'" :ui="{ content: tab === 'sports' ? 'sm:max-w-6xl' : 'sm:max-w-3xl' }">
    <template #body>
      <div class="space-y-4">
        <ContentSourceRefreshSummary v-if="source" :source="source" :job="job" />
        <div class="flex flex-wrap gap-2">
          <UButton size="sm" :variant="tab === 'references' ? 'soft' : 'ghost'" :aria-pressed="tab === 'references'" @click="tab = 'references'">References</UButton>
          <UButton
            v-if="source?.source_type === 'sports_schedule'"
            size="sm"
            :variant="tab === 'sports' ? 'soft' : 'ghost'"
            :aria-pressed="tab === 'sports'"
            @click="tab = 'sports'"
          >Sports schedule</UButton>
          <UButton v-if="tab === 'references' && !source?.archived_at && !referenceOpen" size="sm" color="neutral" variant="outline" @click="startReference">Add manual reference</UButton>
          <UButton v-if="tab === 'sports' && !source?.archived_at && !matchOpen" size="sm" color="neutral" variant="outline" @click="startMatch()">Add fixture from source</UButton>
        </div>
        <form v-if="tab === 'references' && referenceOpen" class="space-y-3 rounded-md border border-default p-3" @submit.prevent="addReference">
          <label class="block space-y-1 text-sm"><span>Title</span><UInput v-model="reference.title" required class="w-full" /></label>
          <label class="block space-y-1 text-sm"><span>Original URL</span><UInput v-model="reference.url" type="url" required class="w-full" /></label>
          <label class="block space-y-1 text-sm"><span>Original content ID (optional)</span><UInput v-model="reference.originalId" maxlength="255" class="w-full" /></label>
          <label class="block space-y-1 text-sm"><span>Reference notes or excerpt</span><UTextarea v-model="reference.text" :rows="4" required class="w-full" /></label>
          <label class="block space-y-1 text-sm"><span>Original publication time in Asia/Manila</span><UInput v-model="reference.published" type="datetime-local" class="w-full" /></label>
          <UAlert v-if="referenceError" color="error" variant="soft" :description="referenceError" />
          <div class="flex justify-end gap-2">
            <UButton type="button" color="neutral" variant="outline" size="sm" :disabled="saving" @click="referenceOpen = false">Cancel</UButton>
            <UButton type="submit" size="sm" :loading="saving">Save reference</UButton>
          </div>
        </form>
        <form v-if="tab === 'sports' && matchOpen" class="grid gap-3 rounded-md border border-default p-3 sm:grid-cols-2" @submit.prevent="saveMatch">
          <label class="space-y-1 text-sm"><span>Fixture ID</span><UInput v-model="fixture.key" required maxlength="255" :readonly="matchEditing" class="block" /></label>
          <label class="space-y-1 text-sm"><span>Schedule source URL</span><UInput v-model="fixture.url" required type="url" class="block" /></label>
          <label class="space-y-1 text-sm"><span>Sport</span><UInput v-model="fixture.sport" required maxlength="80" class="block" /></label>
          <label class="space-y-1 text-sm"><span>League</span><UInput v-model="fixture.league" required maxlength="100" class="block" /></label>
          <label class="space-y-1 text-sm"><span>Team A</span><UInput v-model="fixture.teamA" required maxlength="200" class="block" /></label>
          <label class="space-y-1 text-sm"><span>Team B</span><UInput v-model="fixture.teamB" required maxlength="200" class="block" /></label>
          <label class="space-y-1 text-sm"><span>Confirmed local start time</span><UInput v-model="fixture.start" type="datetime-local" class="block" /></label>
          <label class="space-y-1 text-sm"><span>Source timezone</span><UInput v-model="fixture.zone" placeholder="Asia/Manila" maxlength="64" :required="!!fixture.start" class="block" /></label>
          <label class="space-y-1 text-sm"><span>Status</span><USelect v-model="fixture.status" :items="sportsStatuses" class="block capitalize" /></label>
          <label class="space-y-1 text-sm"><span>Venue</span><UInput v-model="fixture.venue" maxlength="255" class="block" /></label>
          <UAlert v-if="matchError" color="error" :description="matchError" class="sm:col-span-2" />
          <div class="flex gap-2 sm:col-span-2">
            <UButton type="submit" size="sm" :loading="saving">Save fixture</UButton>
            <UButton color="neutral" variant="outline" size="sm" :disabled="saving" @click="matchOpen = false">Cancel</UButton>
          </div>
        </form>
        <AppErrorState v-if="error" :message="error" retryable @retry="load" />
        <USkeleton v-else-if="loading" class="h-36 w-full" />
        <template v-else-if="tab === 'references'">
          <AppEmptyState v-if="!items.length" title="No saved references" description="Refresh the source or add a manual reference." />
          <ul v-else class="divide-y divide-default rounded-md border border-default">
            <li v-for="item in items" :key="item.id" class="space-y-1.5 p-3">
              <p class="text-sm font-medium">{{ item.title }}</p>
              <p class="text-xs text-muted">
                {{ item.retrieval_method.replaceAll('_', ' ') }} · Retrieved {{ formatDateTime(item.retrieved_at) }}
                <template v-if="item.published_at"> · Published {{ formatDateTime(item.published_at) }}</template>
              </p>
              <p v-if="item.original_id" class="text-xs text-muted">Original ID {{ item.original_id }}</p>
              <details v-if="item.extracted_text" class="text-xs">
                <summary class="cursor-pointer text-primary">Show extracted information</summary>
                <p class="mt-2 whitespace-pre-wrap break-words">{{ item.extracted_text }}</p>
              </details>
              <div class="flex items-center gap-3">
                <UButton size="xs" color="neutral" variant="outline" :aria-expanded="jsonId === item.id" @click="jsonId = jsonId === item.id ? null : item.id">
                  {{ jsonId === item.id ? 'Hide JSON' : 'View JSON' }}
                </UButton>
                <a v-if="publicHttpLink(item.source_url)" :href="publicHttpLink(item.source_url)" target="_blank" rel="noopener noreferrer" class="text-xs text-primary">Open original</a>
              </div>
              <pre v-if="jsonId === item.id" class="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded bg-elevated p-3 text-xs">{{ JSON.stringify(item.structured_data ?? item, null, 2) }}</pre>
            </li>
          </ul>
        </template>
        <template v-else>
          <AppEmptyState v-if="!matches.length" title="No saved matches" description="Refresh the schedule or add a verified fixture." />
          <div v-else class="overflow-x-auto rounded-md border border-default">
            <table class="w-full min-w-[54rem] text-left text-xs">
              <caption class="p-3 text-left text-muted">Dates and times in Asia/Manila</caption>
              <thead class="border-y border-default bg-elevated text-muted">
                <tr>
                  <th v-for="heading in ['League', 'Team A', 'Team B', 'Match date', 'Match time', 'Match status', 'Last updated', 'Actions']" :key="heading" scope="col" class="whitespace-nowrap px-3 py-2 font-medium">{{ heading }}</th>
                </tr>
              </thead>
              <tbody v-for="{ match, start } in matchRows" :key="match.id" class="border-b border-default last:border-0">
                <tr class="align-top">
                  <td class="px-3 py-3 font-medium">{{ match.league }}<span class="block font-normal text-muted">{{ match.sport }}</span></td>
                  <td class="px-3 py-3">{{ match.team_a }}</td>
                  <td class="px-3 py-3">{{ match.team_b }}</td>
                  <td class="whitespace-nowrap px-3 py-3">{{ start?.date ?? 'Unconfirmed' }}</td>
                  <td class="whitespace-nowrap px-3 py-3">{{ start?.time ?? 'Unconfirmed' }}</td>
                  <td class="px-3 py-3">{{ humanizeCategory(match.status) }}</td>
                  <td class="px-3 py-3">{{ formatDateTime(match.updated_at) }}</td>
                  <td class="px-3 py-2">
                    <div class="flex flex-wrap items-center gap-2">
                      <UButton size="xs" color="neutral" variant="outline" :aria-expanded="jsonId === match.id" @click="jsonId = jsonId === match.id ? null : match.id">
                        {{ jsonId === match.id ? 'Hide JSON' : 'View JSON' }}
                      </UButton>
                      <UButton v-if="!source?.archived_at" size="xs" color="neutral" variant="ghost" @click="startMatch(match)">Edit fixture</UButton>
                      <a v-if="publicHttpLink(match.source_url)" :href="publicHttpLink(match.source_url)" target="_blank" rel="noopener noreferrer" class="text-primary">Open source</a>
                    </div>
                  </td>
                </tr>
                <tr v-if="match.venue || (!start && (match.reported_date || match.reported_time))">
                  <td colspan="8" class="px-3 pb-2 text-muted">
                    <span v-if="!start && (match.reported_date || match.reported_time)" class="mr-3">Source reports {{ [match.reported_date, match.reported_time, match.source_timezone].filter(Boolean).join(' · ') }}</span>
                    {{ match.venue }}
                  </td>
                </tr>
                <tr v-if="jsonId === match.id">
                  <td colspan="8" class="px-3 pb-3">
                    <pre class="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded bg-elevated p-3">{{ JSON.stringify(match.structured_data ?? match, null, 2) }}</pre>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>
    </template>
  </UModal>
</template>
