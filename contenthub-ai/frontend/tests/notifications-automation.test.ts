import { describe, expect, it } from 'vitest'
import { automationLabels } from '~/utils/automation'
import { SIDEBAR_MODULES } from '~/utils/navigation'

describe('backlink monitoring automation & notifications navigation', () => {
  it('registers backlink_live_check in automationLabels', () => {
    expect(automationLabels.backlink_live_check).toBe('Backlink link existence check')
  })

  it('includes Notifications module in sidebar navigation', () => {
    const item = SIDEBAR_MODULES.find(m => m.id === 'notifications')
    expect(item).toBeDefined()
    expect(item?.to).toBe('/notifications')
    expect(item?.icon).toBe('Bell')
    expect(item?.implemented).toBe(true)
  })
})
