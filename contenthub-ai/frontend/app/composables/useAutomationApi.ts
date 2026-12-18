import type {
  AutomationJob,
  AutomationJobAction,
  AutomationJobList,
  AutomationKind,
  AutomationRule,
  AutomationRuleInput,
  AutomationSettings,
} from '~/types/automation'

const root = '/api/v1/automation'

export function useAutomationApi() {
  const { request } = useApiClient()
  const rulesPath = `${root}/rules`

  return {
    getSettings: () => request<AutomationSettings>(`${root}/settings`),
    setPaused: (paused: boolean) => request<AutomationSettings>(`${root}/settings`, {
      method: 'PUT',
      body: { paused },
    }),
    listRules: () => request<{ items: AutomationRule[] }>(rulesPath),
    saveRule: (kind: AutomationKind, rule: AutomationRuleInput, approve = false) =>
      request<AutomationRule>(`${rulesPath}/${kind}`, { method: 'PUT', body: { ...rule }, query: { approve_integration: String(approve) } }),
    runRule: (kind: AutomationKind, dryRun: boolean) =>
      request<{ queued: number }>(`${rulesPath}/${kind}/run`, {
        method: 'POST',
        body: { dry_run: dryRun },
      }),
    runDue: () => request<{ queued: number }>(`${root}/run-due`, { method: 'POST' }),
    listJobs: (query: Record<string, string | number | undefined>) =>
      request<AutomationJobList>(`${root}/jobs`, { query }),
    getJob: (jobId: number) => request<AutomationJob>(`${root}/jobs/${jobId}`),
    changeJob: (jobId: number, action: AutomationJobAction) =>
      request<AutomationJob>(`${root}/jobs/${jobId}/actions/${action}`, { method: 'POST' }),
  }
}
