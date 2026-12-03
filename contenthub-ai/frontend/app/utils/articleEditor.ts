import { Image } from '@tiptap/extension-image'
import StarterKit from '@tiptap/starter-kit'
import type { Editor } from '@tiptap/vue-3'

export const articleEditorExtensions = [
  StarterKit.configure({ link: { openOnClick: false } }),
  Image,
]

function escapeHtml(text: string) {
  return text
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#039;')
}

export function hydrateArticleEditor(
  editor: Pick<Editor, 'commands'>,
  article: { body_html: string, body_markdown: string },
) {
  const content = article.body_html
    || (article.body_markdown
      ? `<p>${escapeHtml(article.body_markdown).replaceAll('\n', '<br>')}</p>`
      : '')
  editor.commands.setContent(content, { emitUpdate: false })
}

export function serializeArticleBody(editor: Pick<Editor, 'isEmpty' | 'getHTML'>): string {
  return editor.isEmpty ? '' : editor.getHTML()
}


export function hasArticleBody(article: { body_html: string, body_markdown: string }): boolean {
  const html = article.body_html.trim()
  return !!article.body_markdown.trim() || (!!html && !/^(?:<p>\s*(?:<br\s*\/?>\s*)?<\/p>\s*)+$/i.test(html))
}
