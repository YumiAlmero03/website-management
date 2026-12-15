import { describe, expect, it } from 'vitest'
import {
  isTaskOverdue,
  isoToManilaInput,
  manilaInputToIso,
  validateTaskActionUrl,
} from '~/utils/tasks'

describe('admin tasks helpers', () => {
  it('validates internal action URLs and blocks external or protocol-relative URLs', () => {
    expect(validateTaskActionUrl('')).toBeNull()
    expect(validateTaskActionUrl('/editorial-planner')).toBeNull()
    expect(validateTaskActionUrl('/websites/1')).toBeNull()
    expect(validateTaskActionUrl('https://evil.example')).toContain('starting with /')
    expect(validateTaskActionUrl('//evil.example')).toContain('starting with /')
    expect(validateTaskActionUrl('javascript:alert(1)')).toContain('starting with /')
  })

  it('converts between Asia/Manila datetime-local strings and UTC ISO timestamps', () => {
    const iso = manilaInputToIso('2026-12-14T18:00')
    expect(iso).toBe('2026-12-14T10:00:00.000Z')
    expect(isoToManilaInput(iso)).toBe('2026-12-14T18:00')
    expect(manilaInputToIso('')).toBeNull()
    expect(isoToManilaInput(null)).toBe('')
  })

  it('flags overdue only for pending tasks with past due dates', () => {
    const now = new Date('2026-12-14T12:00:00.000Z')
    expect(isTaskOverdue({ status: 'pending', due_at: '2026-12-14T10:00:00.000Z' }, now)).toBe(true)
    expect(isTaskOverdue({ status: 'pending', due_at: '2026-12-14T14:00:00.000Z' }, now)).toBe(false)
    expect(isTaskOverdue({ status: 'done', due_at: '2026-12-14T10:00:00.000Z' }, now)).toBe(false)
    expect(isTaskOverdue({ status: 'pending', due_at: null }, now)).toBe(false)
  })
})
