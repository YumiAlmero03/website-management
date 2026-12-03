import type { DailyActivity } from '~/types/automation'

type Metric = Exclude<keyof DailyActivity, 'date' | 'timezone'>

export const dailyActivityGroups: { name: string; metrics: { key: Metric; label: string }[] }[] = [
  {
    name: 'Website monitoring',
    metrics: [
      { key: 'websites_scanned', label: 'Websites scanned' },
      { key: 'new_content', label: 'New content' },
      { key: 'updated_content', label: 'Updated content' },
      { key: 'keywords_extracted', label: 'Keywords extracted' },
      { key: 'pending_content_approvals', label: 'Pending content approvals' },
    ],
  },
  {
    name: 'Social publishing',
    metrics: [
      { key: 'social_drafts_generated', label: 'Drafts generated' },
      { key: 'pending_social_approvals', label: 'Pending social approvals' },
      { key: 'published_posts', label: 'Published posts' },
    ],
  },
  {
    name: 'Search visibility',
    metrics: [
      { key: 'urls_inspected', label: 'URLs inspected' },
      { key: 'newly_indexed_urls', label: 'Newly indexed URLs' },
      { key: 'backlinks_verified', label: 'Backlinks verified' },
    ],
  },
  {
    name: 'Automation and resources',
    metrics: [
      { key: 'failed_tasks', label: 'Failed tasks' },
      { key: 'deferred_tasks', label: 'Deferred tasks' },
      { key: 'blocked_dependencies', label: 'Blocked dependencies' },
      { key: 'resource_guardian_events', label: 'Resource Guardian events' },
    ],
  },
  {
    name: 'Gemini usage',
    metrics: [
      { key: 'gemini_requests', label: 'Requests' },
      { key: 'gemini_input_tokens', label: 'Input tokens' },
      { key: 'gemini_output_tokens', label: 'Output tokens' },
    ],
  },
]

export function readDailyActivity(value: unknown): DailyActivity | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null
  const item = value as Record<string, unknown>
  if (typeof item.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(item.date)) return null
  if (typeof item.timezone !== 'string' || !item.timezone) return null
  const countsValid = dailyActivityGroups.every(group => group.metrics.every(({ key }) => {
    const count = item[key]
    return typeof count === 'number' && Number.isInteger(count) && count >= 0
  }))
  return countsValid ? value as DailyActivity : null
}
