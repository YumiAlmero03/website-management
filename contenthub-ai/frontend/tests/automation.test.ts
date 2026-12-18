import { describe, expect, it } from 'vitest'
import { automationLabels, automationStatuses, automationTarget, dateBoundary, describeSchedule, getRuleInput, intendedActions, operationCount, visibleJobActions } from '../app/utils/automation'
import { findModuleByRoute } from '../app/utils/navigation'
import { dailyActivityGroups, readDailyActivity } from '../app/utils/dailyActivity'
import type { AutomationRuleInput } from '../app/types/automation'

const rule: AutomationRuleInput = {
  enabled: true,
  frequency: 'specific_days',
  timezone: 'Asia/Manila',
  notes: 'Checks my website for new pages.',
  time: '09:30',
  weekdays: [0, 4],
  interval_minutes: 60,
  day_of_month: 1,
  priority: 50,
  max_attempts: 3,
}

describe('Automation management', () => {
  it('enables the Automation navigation and labels selected local schedule days', () => {
    expect(findModuleByRoute('/automation')?.implemented).toBe(true)
    expect(describeSchedule(rule)).toBe('Mon, Fri at 09:30')
    expect(describeSchedule({ ...rule, frequency: 'hourly' })).toBe('Hourly at :30')
  })

  it('distinguishes global jobs, website jobs and skipped work', () => {
    expect(automationTarget({ website_id: null, website_name: null })).toBe('Global')
    expect(automationTarget({ website_id: 8, website_name: 'Sports' })).toBe('Sports')
    expect(automationTarget({ website_id: 8, website_name: null })).toBe('Website #8')
    expect(automationStatuses.skipped.label).toBe('Skipped')
    expect(visibleJobActions({ status: 'skipped', error_code: 'INELIGIBLE' })).toEqual([])
    expect(describeSchedule({ ...rule, frequency: 'weekly', weekdays: [2] })).toBe('Weekly · Wed at 09:30')
  })

  it('copies schedule inputs without mutating the loaded global rules', () => {
    const editable = getRuleInput(rule)
    editable.weekdays.push(6)
    expect(rule.weekdays).toEqual([0, 4])
    expect(editable.notes).toBe(rule.notes)
  })

  it('uses inclusive calendar-day boundaries in the display timezone', () => {
    expect(dateBoundary('2026-12-02', false, 'Asia/Manila')).toBe('2026-12-01T16:00:00.000Z')
    expect(dateBoundary('2026-12-02', true, 'Asia/Manila')).toBe('2026-12-02T15:59:59.999Z')
    expect(dateBoundary('', false, 'Asia/Manila')).toBeUndefined()
  })

  it('keeps ambiguous publication results and running jobs out of unsafe controls', () => {
    expect(visibleJobActions({ status: 'needs_verification', error_code: null })).toEqual([])
    expect(visibleJobActions({ status: 'running', error_code: null })).toEqual([])
    expect(visibleJobActions({ status: 'deferred', error_code: 'RESOURCE_GUARDIAN' })).toEqual(['pause', 'cancel'])
    expect(visibleJobActions({ status: 'pending', error_code: 'OPERATOR_PAUSE' })).toEqual(['resume', 'cancel'])
    expect(visibleJobActions({ status: 'failed', error_code: 'NETWORK' })).toEqual(['retry'])
  })

  it('distinguishes unavailable operation counts from zero and displays actionable dry-run strings only', () => {
    const result = { processed: 0, api_calls: null, intended_actions: ['Inspect saved URLs', { internal: 'metadata' }] }
    expect(operationCount(result, ['records_processed', 'processed'])).toBe(0)
    expect(operationCount(result, ['api_calls'])).toBeNull()
    expect(intendedActions(result)).toEqual(['Inspect saved URLs'])
  })

  it('includes labels for all Phase 6.2 backlink indexing automation kinds', () => {
    expect(automationLabels.backlink_detect).toBe('New backlink detection')
    expect(automationLabels.backlink_verify).toBe('Backlink verification')
    expect(automationLabels.backlink_indexnow).toBe('IndexNow submission')
    expect(automationLabels.backlink_google_inspect).toBe('Backlink Google inspection')
    expect(automationLabels.backlink_index_recheck).toBe('Backlink index rechecks')
    expect(automationLabels.planned_keywords_generate).toBe('Planned keyword generation')
  })
})

describe('Saved daily activity', () => {
  const counts = Object.fromEntries(
    dailyActivityGroups.flatMap(group => group.metrics.map(({ key }) => [key, 0])),
  )
  const snapshot = { date: '2026-12-02', timezone: 'Asia/Manila', ...counts }

  it('uses historical counts and date from a completed report', () => {
    const saved = readDailyActivity({ ...snapshot, social_drafts_generated: 2 })
    expect(saved?.date).toBe('2026-12-02')
    expect(saved?.social_drafts_generated).toBe(2)
    expect(saved?.published_posts).toBe(0)
  })

  it('keeps incomplete or non-numeric results out of the historical summary', () => {
    expect(readDailyActivity(null)).toBeNull()
    expect(readDailyActivity({ date: snapshot.date })).toBeNull()
    expect(readDailyActivity({ ...snapshot, published_posts: '0' })).toBeNull()
  })
})
