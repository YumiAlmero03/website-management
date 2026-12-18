import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { SIDEBAR_MODULES } from '../app/utils/navigation'

const aiManagementSource = readFileSync(
  resolve(__dirname, '../app/pages/ai-management.vue'),
  'utf-8',
)
const promptLogsSource = readFileSync(
  resolve(__dirname, '../app/pages/prompt-logs.vue'),
  'utf-8',
)

describe('AI Management LocalAI & Web Fetch UI integration', () => {
  it('keeps Web Fetch inside AI Management without adding a redundant sidebar module', () => {
    expect(SIDEBAR_MODULES.find((m) => m.id === 'ai-management')?.implemented).toBe(true)
    expect(SIDEBAR_MODULES.find((m) => m.id === 'web-fetch')).toBeUndefined()
  })

  it('includes LocalAI health, Test Model, Web Fetch Settings, and Test Web Fetch controls', () => {
    expect(aiManagementSource).toContain('/api/v1/ai/localai/health')
    expect(aiManagementSource).toContain('/api/v1/ai/web-fetch/settings')
    expect(aiManagementSource).toContain('/api/v1/ai/web-fetch/test')
    expect(aiManagementSource).toContain('LocalAI Runtime Health')
    expect(aiManagementSource).toContain('Test Model')
    expect(aiManagementSource).toContain('Web Fetch Settings')
    expect(aiManagementSource).toContain('Fetch and Analyze')
    expect(aiManagementSource).toContain('http://localai:8080/v1')
    expect(aiManagementSource).toContain('localAiHealth.value?.request_timeout_seconds ?? 300')
    expect(aiManagementSource).toContain('localAiHealth.request_timeout_seconds')
    expect(aiManagementSource).toContain('localAiHealth.value?.selected_model')
  })

  it('registers web_fetch_analysis label and start-to-finish processing view in Prompt Logs', () => {
    expect(promptLogsSource).toContain("web_fetch_analysis: 'Web Fetch analysis'")
    expect(promptLogsSource).toContain("{ label: 'Processing', value: 'processing' }")
    expect(promptLogsSource).toContain('Execution log (start to finish)')
    expect(promptLogsSource).toContain('AI process is still running')
    expect(promptLogsSource).toContain('isDetailProcessing')
  })
})
