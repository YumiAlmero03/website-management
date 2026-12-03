import type { Toast } from '@nuxt/ui/composables/useToast'

export type ToastActionItem = NonNullable<Toast['actions']>[number]

export function buildToastCopyText(toast: Partial<Toast>): string {
  const parts: string[] = []
  if (typeof toast.title === 'string' && toast.title.trim()) {
    parts.push(toast.title.trim())
  }
  if (typeof toast.description === 'string' && toast.description.trim()) {
    parts.push(toast.description.trim())
  }
  return parts.join('\n')
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof window === 'undefined' || !text) {
    return false
  }
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  }
  catch {
    // Fallback below for non-HTTPS origins
  }
  try {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(textarea)
    return ok
  }
  catch {
    return false
  }
}

export function ensureCopyActionOnToast(
  toast: Toast,
  updateToast: (id: string | number, patch: Omit<Partial<Toast>, 'id'>) => void,
): Toast | null {
  const copyText = buildToastCopyText(toast)
  if (!copyText) {
    return null
  }
  const existingActions = Array.isArray(toast.actions) ? [...toast.actions] : []
  const alreadyHasCopy = existingActions.some(
    (action) =>
      typeof action.label === 'string'
      && ['copy', 'copied'].includes(action.label.trim().toLowerCase()),
  )
  if (alreadyHasCopy) {
    return null
  }

  const copyAction: ToastActionItem = {
    icon: 'i-lucide-copy',
    label: 'Copy',
    color: 'neutral',
    variant: 'outline',
    size: 'xs',
    closeOnClick: false,
    onClick: (event?: Event) => {
      event?.stopPropagation?.()
      void copyTextToClipboard(copyText).then((copied) => {
        if (!copied) {
          return
        }
        const copiedAction: ToastActionItem = {
          icon: 'i-lucide-check',
          label: 'Copied',
          color: 'success',
          variant: 'soft',
          size: 'xs',
          closeOnClick: false,
          onClick: (ev?: Event) => {
            ev?.stopPropagation?.()
          },
        }
        updateToast(toast.id, {
          actions: [...existingActions, copiedAction],
          duration: toast.duration,
        })
      })
    },
  }

  return {
    ...toast,
    actions: [...existingActions, copyAction],
  }
}
