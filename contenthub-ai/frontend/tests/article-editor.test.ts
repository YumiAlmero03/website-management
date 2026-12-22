import { Editor } from '@tiptap/vue-3'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  analyzeArticleStructure,
  articleEditorExtensions,
  canRegenerateArticle,
  canRetrySourceGeneration,
  hasArticleBody,
  hydrateArticleEditor,
  isSafeArticleImageUrl,
  isSafeHttpUrl,
  serializeArticleBody,
} from '~/utils/articleEditor'
import { BannedWordHighlights, highlightBannedWords } from '~/utils/bannedWordHighlights'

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

  it('highlights reported prose across formatting without saving highlight marks', () => {
    const update = vi.fn()
    editor = new Editor({ extensions: [...articleEditorExtensions, BannedWordHighlights], onUpdate: update })
    const body = '<p><code>High risk</code> <a href="https://example.test/high-risk">HIGH <strong>risk</strong></a>.</p>'
      + '<h2>Analysis</h2><p>Riskier. risk_flag. riskFlag. https://example.test/risk. A risk.</p>'
    hydrateArticleEditor(editor, { body_html: body, body_markdown: '' })

    highlightBannedWords(editor, [
      { phrase: 'high risk', section: 'Introduction', count: 1 },
      { phrase: 'risk', section: 'Body (Analysis)', count: 1 },
    ])

    const view = editor.view.dom
    const linkedHighlights = view.querySelectorAll('a [data-banned-word="high risk"]')
    expect(Array.from(linkedHighlights, item => item.textContent).join('')).toBe('HIGH risk')
    expect(view.querySelector('code [data-banned-word]')).toBeNull()
    expect(Array.from(view.querySelectorAll('[data-banned-word="risk"]'), item => item.textContent)).toEqual(['risk'])
    expect(serializeArticleBody(editor)).not.toContain('data-banned-word')
    expect(update).not.toHaveBeenCalled()

    highlightBannedWords(editor, [])
    expect(view.querySelector('[data-banned-word]')).toBeNull()
  })

  it('highlights nested FAQ paragraphs in their reported ending section', () => {
    editor = new Editor({ extensions: [...articleEditorExtensions, BannedWordHighlights] })
    hydrateArticleEditor(editor, {
      body_html: '<h2>FAQs</h2><h3>What is allowed?</h3><p>A risky claim.</p>'
        + '<h2>Other notes</h2><p>A risky claim.</p>',
      body_markdown: '',
    })

    highlightBannedWords(editor, [{ phrase: 'risky claim', section: 'Ending (FAQs)', count: 1 }])

    const matches = editor.view.dom.querySelectorAll('[data-banned-word="risky claim"]')
    expect(matches).toHaveLength(1)
    expect(matches[0]?.closest('p')?.previousElementSibling?.textContent).toBe('What is allowed?')
  })

  it('keeps editor offsets for normalized prose and skips technical identifiers', () => {
    editor = new Editor({ extensions: [...articleEditorExtensions, BannedWordHighlights] })
    hydrateArticleEditor(editor, {
      body_html: '<p>BigPromise. BigPromise::label. Risk::label. Risk. Un goût&nbsp;rare.</p>',
      body_markdown: '',
    })

    highlightBannedWords(editor, [
      { phrase: 'bigpromise', section: 'Introduction', count: 1 },
      { phrase: 'risk', section: 'Introduction', count: 1 },
      { phrase: 'goût rare', section: 'Introduction', count: 1 },
    ])

    const highlights = Array.from(editor.view.dom.querySelectorAll('[data-banned-word]'))
    expect(highlights.map(item => item.textContent)).toEqual(['BigPromise', 'Risk', 'goût\u00a0rare'])
  })

  it('analyzes headings, word count, and internal vs external links in WYSIWYG HTML', () => {
    const html = [
      '<h1>Main Guide</h1>',
      '<p>Explore <a href="https://bygame.ph/">ByGame Home</a> and <a href="https://www.bygame.ph/slots">Slots</a>.</p>',
      '<h2>Key Features</h2>',
      '<h3>Mobile Play</h3>',
      '<p>Read external docs on <a href="https://example.org/docs">Example Docs</a>.</p>',
    ].join('')

    const stats = analyzeArticleStructure(html, 'bygame.ph')
    expect(stats.headingCount).toBe(3)
    expect(stats.headings).toEqual([
      { level: 1, text: 'Main Guide' },
      { level: 2, text: 'Key Features' },
      { level: 3, text: 'Mobile Play' },
    ])
    expect(stats.linkCount).toBe(3)
    expect(stats.internalLinkCount).toBe(2)
    expect(stats.wordCount).toBeGreaterThan(10)
    expect(isSafeHttpUrl('https://bygame.ph/slots')).toBe(true)
    expect(isSafeHttpUrl('javascript:alert(1)')).toBe(false)
    expect(isSafeArticleImageUrl('https://bygame.ph/cover.png')).toBe(true)
    expect(isSafeArticleImageUrl('/api/v1/media/public/15/abcdef1234')).toBe(true)
    expect(isSafeArticleImageUrl('/etc/passwd')).toBe(false)
    expect(isSafeArticleImageUrl('javascript:alert(1)')).toBe(false)
  })

  it('supports H1-H4 headings, ordered lists, blockquotes, and internal link insertion', () => {
    editor = new Editor({ extensions: articleEditorExtensions })
    editor.chain().focus().insertContent('Section Heading').toggleHeading({ level: 2 }).run()
    editor.chain().focus().enter().insertContent({
      type: 'text',
      text: 'ByGame Homepage',
      marks: [{ type: 'link', attrs: { href: 'https://bygame.ph/' } }],
    }).run()

    const html = serializeArticleBody(editor)
    expect(html).toContain('<h2>Section Heading</h2>')
    expect(html).toContain('href="https://bygame.ph/"')
    expect(html).toContain('ByGame Homepage')
  })

  it('offers a source retry only for empty waiting blog drafts', () => {
    const waiting = { status: 'awaiting_source_update', body_html: '<p></p>', body_markdown: '', blog_planner: true }
    expect(canRetrySourceGeneration(null)).toBe(false)
    expect(canRetrySourceGeneration(waiting)).toBe(true)
    expect(canRetrySourceGeneration({ ...waiting, blog_planner: false })).toBe(false)
    expect(canRetrySourceGeneration({ ...waiting, blog_planner: false, website_blog: { status: waiting.status } })).toBe(true)
    expect(canRetrySourceGeneration({ ...waiting, website_blog: { status: 'cancelled' } })).toBe(false)
    expect(canRetrySourceGeneration({ ...waiting, status: 'needs_review' })).toBe(false)
    expect(canRetrySourceGeneration({ ...waiting, body_markdown: 'Saved match preview' })).toBe(false)
    expect(canRetrySourceGeneration({ ...waiting, body_html: '<p>Saved match preview</p>' })).toBe(false)
  })

  it('enables article regeneration only for non-empty non-published articles', () => {
    expect(canRegenerateArticle(null)).toBe(false)
    expect(canRegenerateArticle({ status: 'draft', body_html: '', body_markdown: '' })).toBe(false)
    expect(canRegenerateArticle({ status: 'draft', body_html: '<p></p>', body_markdown: '' })).toBe(false)

    for (const status of ['draft', 'pending_review', 'needs_review', 'approved']) {
      expect(canRegenerateArticle({
        status,
        body_html: '<h2>Section</h2><p>Draft body</p>',
        body_markdown: '',
      })).toBe(true)
    }

    for (const status of ['published', 'archived']) {
      expect(canRegenerateArticle({
        status,
        body_html: '<h2>Section</h2><p>Published body</p>',
        body_markdown: '',
      })).toBe(false)
    }
  })
})
