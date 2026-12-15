export type TaskStatus = 'pending' | 'done'
export type TaskPriority = 'high' | 'normal' | 'low'
export type TaskCategory = 'editorial' | 'error' | 'publishing' | 'backlinks' | 'maintenance' | 'general'
export type TaskSource = 'manual' | 'system' | 'assistant'

export interface AdminTask {
  id: number
  title: string
  description: string | null
  notes: string | null
  status: TaskStatus
  priority: TaskPriority
  category: TaskCategory
  source: TaskSource
  created_by_label: string
  updated_by_label: string | null
  website_id: number | null
  website_name: string | null
  action_url: string | null
  dedupe_key: string | null
  user_modified: boolean
  due_at: string | null
  completed_at: string | null
  metadata_json: Record<string, unknown> | null
  created_at: string
  updated_at: string
}

export interface AdminTaskCounts {
  pending: number
  done: number
  high_priority: number
  manual: number
  system: number
  assistant: number
}

export interface AdminTaskListResponse {
  pending: AdminTask[]
  done: AdminTask[]
  counts: AdminTaskCounts
  synced_at: string | null
}

export interface AdminTaskStatsResponse {
  pending_count: number
  high_priority_count: number
  done_count: number
}

export interface AdminTaskSyncResponse {
  created: number
  updated: number
  resolved: number
  pending_count: number
}

export interface AdminTaskCreateInput {
  title: string
  description?: string | null
  notes?: string | null
  priority?: TaskPriority
  category?: TaskCategory
  source?: 'manual' | 'assistant'
  website_id?: number | null
  action_url?: string | null
  due_at?: string | null
}

export interface AdminTaskUpdateInput {
  title?: string
  description?: string | null
  notes?: string | null
  status?: TaskStatus
  priority?: TaskPriority
  category?: TaskCategory
  website_id?: number | null
  action_url?: string | null
  due_at?: string | null
}
