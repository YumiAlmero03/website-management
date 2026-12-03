import { describe, expect, it, vi } from 'vitest'
import type { Toast } from '@nuxt/ui/composables/useToast'
import { buildToastCopyText, ensureCopyActionOnToast } from '../app/utils/toastCopy'

describe('Toast popup copy button', () => {
  it('combines title and description with a newline', () => {
    expect(
      buildToastCopyText({
        title: 'Publish blocked',
        description: 'Resolve preflight checks before publishing.',
      }),
    ).toBe('Publish blocked\nResolve preflight checks before publishing.')
  })

  it('handles title-only and empty toasts cleanly', () => {
    expect(buildToastCopyText({ title: '  Draft saved  ' })).toBe('Draft saved')
    expect(buildToastCopyText({})).toBe('')
  })

  it('appends a non-closing Copy action button once per toast', () => {
    const updateMock = vi.fn()
    const toast: Toast = {
      id: 'toast-1',
      title: 'Publish blocked',
      description: 'Missing target resource.',
      color: 'error',
    }

    const enhanced = ensureCopyActionOnToast(toast, updateMock)
    expect(enhanced).not.toBeNull()
    expect(enhanced?.actions).toHaveLength(1)
    expect(enhanced?.actions?.[0]?.label).toBe('Copy')
    expect(enhanced?.actions?.[0]?.closeOnClick).toBe(false)

    // Calling again on an already-enhanced toast is a no-op
    expect(ensureCopyActionOnToast(enhanced!, updateMock)).toBeNull()
  })
})
