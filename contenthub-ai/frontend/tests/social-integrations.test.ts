import { describe, expect, it } from 'vitest'
import { getSocialAccountStatusBadge } from '../app/types/socialIntegrations'

describe('Centralized social integration status badges', () => {
  it('distinguishes all required Meta authorization and publishing statuses', () => {
    expect(getSocialAccountStatusBadge('discovered')).toEqual({
      label: 'Discovered',
      color: 'warning',
    })
    expect(getSocialAccountStatusBadge('connected')).toEqual({
      label: 'Connected',
      color: 'info',
    })
    expect(getSocialAccountStatusBadge('publishing_permitted')).toEqual({
      label: 'Publishing permitted',
      color: 'success',
    })
    expect(getSocialAccountStatusBadge('missing_permissions')).toEqual({
      label: 'Missing permissions',
      color: 'warning',
    })
    expect(getSocialAccountStatusBadge('reauthorization_required')).toEqual({
      label: 'Reauthorization required',
      color: 'error',
    })
    expect(getSocialAccountStatusBadge('disconnected')).toEqual({
      label: 'Disconnected',
      color: 'neutral',
    })
  })
})
