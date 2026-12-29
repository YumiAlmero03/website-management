import { describe, expect, it } from 'vitest'
import { SIDEBAR_MODULES, filterModulesByQuery, findModuleByRoute } from '~/utils/navigation'

describe('sidebar navigation catalog', () => {
  it('defines the website-centric administrative modules in order with unique routes', () => {
    const labels = SIDEBAR_MODULES.map((item) => item.label)
    expect(labels).toEqual([
      'Dashboard',
      'Tasks',
      'Notifications',
      'Websites',
      'Content Library',
      'Content Sources',
      'Content Approval',
      'Social Media',
      'Keyword Research',
      'Editorial Planner',
      'Blog Generation',
      'Website Blogs',
      'Medium Blogs',
      'Publishing Calendar',
      'Mediums',
      'Connected Accounts',
      'Backlink Indexing',
      'AI Management',
      'Automation',
      'Analytics',
      'System Health',
      'Cron & Scheduler',
      'Logs',
      'Prompt Logs',
      'Settings',
      'Version',
    ])

    expect(labels).not.toContain('Brands')
    const routes = new Set(SIDEBAR_MODULES.map((item) => item.to))
    expect(routes.size).toBe(SIDEBAR_MODULES.length)
  })

  it('resolves routes and filters modules by search query', () => {
    expect(findModuleByRoute('/')?.id).toBe('dashboard')
    expect(findModuleByRoute('/tasks')?.implemented).toBe(true)
    expect(findModuleByRoute('/websites')?.implemented).toBe(true)
    expect(findModuleByRoute('/content-library')?.implemented).toBe(true)
    expect(findModuleByRoute('/content-approval')?.implemented).toBe(true)
    expect(findModuleByRoute('/website-blogs')?.implemented).toBe(true)
    expect(findModuleByRoute('/medium-blogs')?.implemented).toBe(true)
    expect(findModuleByRoute('/prompt-logs')?.implemented).toBe(true)
    expect(findModuleByRoute('/settings')?.phase).toBe(1)
    expect(findModuleByRoute('/version')?.implemented).toBe(true)

    const matches = filterModulesByQuery('gemini')
    expect(matches.some((m) => m.id === 'ai-management')).toBe(true)
    expect(filterModulesByQuery('   ')).toEqual([])
  })
})
