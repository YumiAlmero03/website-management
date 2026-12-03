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
  const rulesPath = (websiteId: number) => `${root}/websites/${websiteId}/rules`

  return {
    getSettings: () => request<AutomationSettings>(`${root}/settings`),
    setPaused: (paused: boolean) => request<AutomationSettings>(`${root}/settings`, {
      method: 'PUT',
      body: { paused },
    }),
    listRules: (websiteId: number) => request<{ items: AutomationRule[] }>(rulesPath(websiteId)),
    saveRule: (websiteId: number, kind: AutomationKind, rule: AutomationRuleInput) =>
      request<AutomationRule>(`${rulesPath(websiteId)}/${kind}`, { method: 'PUT', body: { ...rule } }),
    runRule: (websiteId: number, kind: AutomationKind, dryRun: boolean) =>
      request<AutomationJob>(`${rulesPath(websiteId)}/${kind}/run`, {
        method: 'POST',
        body: { dry_run: dryRun },
      }),
    listJobs: (query: Record<string, string | number | undefined>) =>
      request<AutomationJobList>(`${root}/jobs`, { query }),
    getJob: (jobId: number) => request<AutomationJob>(`${root}/jobs/${jobId}`),
    changeJob: (jobId: number, action: AutomationJobAction) =>
      request<AutomationJob>(`${root}/jobs/${jobId}/actions/${action}`, { method: 'POST' }),
  }
}
