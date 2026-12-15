import type {
  AdminTask,
  TaskCategory,
  TaskPriority,
  TaskSource,
} from '~/types/tasks'

export const TASK_TIMEZONE = 'Asia/Manila'

export const TASK_CATEGORY_OPTIONS: readonly { value: TaskCategory; label: string }[] = [
  { value: 'editorial', label: 'Editorial' },
  { value: 'error', label: 'Error' },
  { value: 'publishing', label: 'Publishing' },
  { value: 'backlinks', label: 'Backlinks' },
  { value: 'maintenance', label: 'Maintenance' },
  { value: 'general', label: 'General' },
]

export const TASK_PRIORITY_OPTIONS: readonly { value: TaskPriority; label: string }[] = [
  { value: 'high', label: 'High' },
  { value: 'normal', label: 'Normal' },
  { value: 'low', label: 'Low' },
]

export const TASK_SOURCE_LABELS: Record<TaskSource, string> = {
  manual: 'Manual',
  system: 'System Check',
  assistant: 'Assistant',
}

export const TASK_CATEGORY_LABELS: Record<TaskCategory, string> = {
  editorial: 'Editorial',
  error: 'Error',
  publishing: 'Publishing',
  backlinks: 'Backlinks',
  maintenance: 'Maintenance',
  general: 'General',
}

export const TASK_PRIORITY_LABELS: Record<TaskPriority, string> = {
  high: 'High',
  normal: 'Normal',
  low: 'Low',
}

export const TASK_QUICK_LINKS: readonly { label: string; path: string }[] = [
  { label: 'Editorial Planner', path: '/editorial-planner' },
  { label: 'Blog Generation', path: '/blog-generation' },
  { label: 'Websites', path: '/websites' },
  { label: 'Mediums', path: '/mediums' },
  { label: 'Website Blogs', path: '/website-blogs' },
  { label: 'Medium Blogs', path: '/medium-blogs' },
  { label: 'Social Media', path: '/social-media' },
  { label: 'Backlink Indexing', path: '/backlink-indexing' },
  { label: 'Automation', path: '/automation' },
  { label: 'Logs', path: '/logs' },
]

export function validateTaskActionUrl(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  if (!trimmed.startsWith('/') || trimmed.startsWith('//')) {
    return 'Quick link must be an internal path starting with / (for example /editorial-planner).'
  }
  if (trimmed.length > 500) {
    return 'Quick link must be at most 500 characters.'
  }
  return null
}

/** Convert an ISO UTC timestamp into a YYYY-MM-DDTHH:mm string in Asia/Manila (UTC+8). */
export function isoToManilaInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return ''
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: TASK_TIMEZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(parsed)
  const map: Record<string, string> = {}
  for (const part of parts) {
    if (part.type !== 'literal') map[part.type] = part.value
  }
  const hour = map.hour === '24' ? '00' : (map.hour || '00')
  return `${map.year}-${map.month}-${map.day}T${hour}:${map.minute}`
}

/** Convert a YYYY-MM-DDTHH:mm Asia/Manila (UTC+8) datetime-local input to an ISO string with +08:00 offset. */
export function manilaInputToIso(input: string): string | null {
  const trimmed = input.trim()
  if (!trimmed) return null
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$/.test(trimmed)) {
    return null
  }
  const normalized = trimmed.length === 16 ? `${trimmed}:00+08:00` : `${trimmed}+08:00`
  const parsed = new Date(normalized)
  if (Number.isNaN(parsed.getTime())) return null
  return parsed.toISOString()
}

export function isTaskOverdue(task: Pick<AdminTask, 'status' | 'due_at'>, now = new Date()): boolean {
  if (task.status !== 'pending' || !task.due_at) return false
  const due = new Date(task.due_at)
  if (Number.isNaN(due.getTime())) return false
  return due.getTime() < now.getTime()
}
