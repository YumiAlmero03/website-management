import { Image } from '@tiptap/extension-image'
import StarterKit from '@tiptap/starter-kit'
import type { Editor } from '@tiptap/vue-3'

export const articleEditorExtensions = [
  StarterKit.configure({
    heading: { levels: [1, 2, 3, 4] },
    link: {
      openOnClick: false,
      autolink: true,
      HTMLAttributes: { rel: 'noopener noreferrer' },
    },
  }),
  Image,
]

export interface ArticleHeadingItem {
  level: number
  text: string
}

export interface ArticleAnchorItem {
  href: string
  text: string
  internal: boolean
}

export interface ArticleStructureSummary {
  wordCount: number
  headingCount: number
  headings: ArticleHeadingItem[]
  linkCount: number
  internalLinkCount: number
  links: ArticleAnchorItem[]
}

export function isSafeHttpUrl(url: string): boolean {
  return /^https?:\/\/\S+$/i.test(url.trim())
}

export function isSafeArticleImageUrl(url: string): boolean {
  const trimmed = url.trim()
  return isSafeHttpUrl(trimmed) || /^\/api\/v1\/media\/public\/\d+\/[a-f0-9]+$/i.test(trimmed)
}

function normalizeHost(domainOrUrl: string): string {
  const raw = domainOrUrl.trim().toLowerCase()
  if (!raw) return ''
  try {
    const parsed = new URL(raw.includes('://') ? raw : `https://${raw}`)
    return parsed.hostname.replace(/^www\./, '')
  }
  catch {
    return raw.replace(/^www\./, '').split('/')[0] ?? ''
  }
}

function isHostMatch(href: string, websiteDomain?: string | null): boolean {
  const siteHost = normalizeHost(websiteDomain || '')
  if (!siteHost) return false
  const linkHost = normalizeHost(href)
  return Boolean(linkHost) && (linkHost === siteHost || linkHost.endsWith(`.${siteHost}`))
}

export function analyzeArticleStructure(
  html: string,
  websiteDomain?: string | null,
): ArticleStructureSummary {
  const raw = (html || '').trim()
  if (!raw) {
    return { wordCount: 0, headingCount: 0, headings: [], linkCount: 0, internalLinkCount: 0, links: [] }
  }
  const headings: ArticleHeadingItem[] = []
  const links: ArticleAnchorItem[] = []
  let plainText = ''

  if (typeof DOMParser !== 'undefined') {
    const doc = new DOMParser().parseFromString(raw, 'text/html')
    plainText = (doc.body?.textContent || '').trim()
    for (const el of Array.from(doc.body?.querySelectorAll('h1, h2, h3, h4') ?? [])) {
      const text = (el.textContent || '').replace(/\s+/g, ' ').trim()
      const level = Number(el.tagName.slice(1))
      if (text && level >= 1 && level <= 4) headings.push({ level, text })
    }
    for (const el of Array.from(doc.body?.querySelectorAll('a[href]') ?? [])) {
      const href = (el.getAttribute('href') || '').trim()
      if (!href) continue
      const text = (el.textContent || '').replace(/\s+/g, ' ').trim() || href
      links.push({ href, text, internal: isHostMatch(href, websiteDomain) })
    }
  }
  else {
    plainText = raw.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
  }

  const words = plainText ? plainText.split(/\s+/).filter(Boolean) : []
  return {
    wordCount: words.length,
    headingCount: headings.length,
    headings,
    linkCount: links.length,
    internalLinkCount: links.filter(item => item.internal).length,
    links,
  }
}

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

export function canRetrySourceGeneration(article: {
  status: string
  body_html: string
  body_markdown: string
  blog_planner: boolean
  website_blog?: { status: string } | null
} | null): boolean {
  return Boolean(article && (article.blog_planner || article.website_blog)
    && article.status === 'awaiting_source_update'
    && (!article.website_blog || article.website_blog.status === 'awaiting_source_update')
    && !hasArticleBody(article))
}

const REGENERABLE_ARTICLE_STATUSES = new Set(['draft', 'pending_review', 'needs_review', 'approved'])

export function canRegenerateArticle(
  article: { status: string, body_html: string, body_markdown: string } | null | undefined,
): boolean {
  return Boolean(article && hasArticleBody(article) && REGENERABLE_ARTICLE_STATUSES.has(article.status))
}
