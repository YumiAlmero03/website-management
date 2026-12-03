import { Editor } from '@tiptap/vue-3'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { articleEditorExtensions, hasArticleBody, hydrateArticleEditor, serializeArticleBody } from '~/utils/articleEditor'

let editor: Editor | undefined

afterEach(() => editor?.destroy())

describe('Article editor persistence', () => {
  it('keeps a hydrated blank workspace eligible for generation', () => {
    const update = vi.fn()
    editor = new Editor({ extensions: articleEditorExtensions, onUpdate: update })

    hydrateArticleEditor(editor, { body_html: '', body_markdown: '' })

    expect(update).not.toHaveBeenCalled()
    expect(serializeArticleBody(editor)).toBe('')
    expect(hasArticleBody({ body_html: '<p></p>', body_markdown: '' })).toBe(false)
  })

  it('restores headings, links, and images after reopening an article', () => {
    const update = vi.fn()
    editor = new Editor({ extensions: articleEditorExtensions, onUpdate: update })
    const body = '<h2>Saved heading</h2><p><a href="https://example.test/guide">Read the guide</a></p><img src="https://example.test/guide.png" alt="Guide image">'

    hydrateArticleEditor(editor, { body_html: body, body_markdown: 'Original Markdown' })

    expect(update).not.toHaveBeenCalled()
    expect(serializeArticleBody(editor)).toContain('<h2>Saved heading</h2>')
    expect(serializeArticleBody(editor)).toContain('href="https://example.test/guide"')
    expect(serializeArticleBody(editor)).toContain('src="https://example.test/guide.png"')
    expect(serializeArticleBody(editor)).toContain('alt="Guide image"')
  })
})
