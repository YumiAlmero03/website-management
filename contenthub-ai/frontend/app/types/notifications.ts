export type NotificationStatus = 'unread' | 'read' | 'resolved'
export type NotificationStatusFilter = 'open' | 'unread' | 'read' | 'resolved' | 'all'
export type NotificationSeverity = 'error' | 'warning' | 'info'

export interface AdminNotificationItem {
  id: number
  category: string
  notification_type: string
  severity: NotificationSeverity
  status: NotificationStatus
  dedupe_key: string | null
  website_id: number | null
  website_name: string | null
  backlink_record_id: number | null
  title: string
  message: string
  referring_url: string | null
  destination_url: string | null
  http_status: number | null
  verification_status: string | null
  action_url: string | null
  metadata_json: Record<string, unknown>
  occurrences: number
  first_detected_at: string
  last_detected_at: string
  read_at: string | null
  resolved_at: string | null
  created_at: string
  updated_at: string
}

export interface NotificationStatsResponse {
  unread_count: number
  open_count: number
  error_count: number
  warning_count: number
  removed_count: number
  not_found_count: number
  inaccessible_count: number
  resolved_count: number
}

export interface AdminNotificationListResponse {
  items: AdminNotificationItem[]
  total: number
  stats: NotificationStatsResponse
}

export interface RunBacklinkLiveCheckResponse {
  websites_checked: number
  total_checked: number
  total_verified: number
  total_missing: number
  notifications_opened: number
  notifications_resolved: number
  summary: string
}

export interface NotificationRecheckResponse {
  notification: AdminNotificationItem
  verified: boolean
  verification_status: string
  http_status: number | null
  message: string
}
