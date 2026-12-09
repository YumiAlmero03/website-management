import { Extension } from '@tiptap/core'
import type { Node } from '@tiptap/pm/model'
import { Plugin, PluginKey } from '@tiptap/pm/state'
import { Decoration, DecorationSet } from '@tiptap/pm/view'
import type { Editor } from '@tiptap/vue-3'
import type { BannedWordViolation } from '~/types/api'

const highlightKey = new PluginKey<DecorationSet>('bannedWordHighlights')
const nonProse = '\uFFFC'
const endingHeadings = new Set(['cta', 'call to action', 'faq', 'faqs', 'frequently asked questions', 'conclusion', 'final thoughts'])
const textSegments = new Intl.Segmenter(undefined, { granularity: 'grapheme' })
const wordCharacter = String.raw`[\p{L}\p{N}\p{M}_]`
const technicalText = new RegExp([
  String.raw`(?:[a-z][a-z0-9+.-]*://|(?:mailto|tel):|www\.)[^\s<>\uFFFC]+`,
  String.raw`[\p{L}\p{N}_.+-]+@[\p{L}\p{N}_.-]+\.[\p{L}\p{N}_]+`,
  String.raw`(?<![\p{L}\p{N}_@#])[@#][\p{L}\p{N}_.-]+`,
  String.raw`(?<!${wordCharacter})(?:[a-z]:[\\/]|(?:\.{1,2})?/)[\p{L}\p{N}_./%+~?=&#\\-]+`,
  String.raw`(?<!${wordCharacter})${wordCharacter}+(?:(?:[./]|::|->)${wordCharacter}+)+`,
  String.raw`(?<!${wordCharacter})[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?!${wordCharacter})`,
  String.raw`\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b`,
  String.raw`(?<!${wordCharacter})[a-z]${wordCharacter}*(?=\([^()\s]*\))`,
].join('|'), 'giu')

export const BannedWordHighlights = Extension.create({
  name: 'bannedWordHighlights',
  addProseMirrorPlugins() {
    return [new Plugin<DecorationSet>({
      key: highlightKey,
      state: {
        init: () => DecorationSet.empty,
        apply: (transaction, old) => transaction.getMeta(highlightKey)
          ?? (transaction.docChanged ? DecorationSet.empty : old),
      },
      props: {
        decorations: state => highlightKey.getState(state),
      },
    })]
  },
})

function bodyText(node: Node, position: number) {
  const sourceOffsets: number[] = []
  let text = ''
  node.forEach((child, offset) => {
    const value = child.text ?? (child.type.name === 'hardBreak' ? '\n' : nonProse)
    text += child.marks.some(mark => mark.type.name === 'code') ? nonProse.repeat(value.length) : value
    for (let char = 0; char < value.length; char++) sourceOffsets.push(position + 1 + offset + char)
  })
  // Mask identifiers with non-space characters so phrases do not match across them.
  const prose = text.replace(technicalText, value => nonProse.repeat(value.length))
  const offsets: Array<{ from: number; to: number }> = []
  let normalized = ''
  for (const { index, segment } of textSegments.segment(prose)) {
    const value = segment.normalize('NFKC')
    const range = { from: sourceOffsets[index]!, to: sourceOffsets[index + segment.length - 1]! + 1 }
    normalized += value
    for (let char = 0; char < value.length; char++) offsets.push(range)
  }
  return { text: normalized, offsets }
}

function phrasePattern(phrase: string): RegExp {
  const escaped = phrase.normalize('NFKC').trim().split(/\s+/u)
    .map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+')
  return new RegExp(`(?<!${wordCharacter})${escaped}(?!${wordCharacter})`, 'giu')
}

export function highlightBannedWords(editor: Editor, violations: BannedWordViolation[]) {
  const matches = violations.filter(item => item.count > 0 && item.phrase.trim()).map(item => ({
    ...item,
    pattern: phrasePattern(item.phrase),
  }))
  const decorations: Decoration[] = []
  let lastHeading = ''
  let ending: { heading: string; level: number } | undefined
  if (matches.length) editor.state.doc.descendants((node, position) => {
    if (node.type.name === 'codeBlock') return false
    if (!node.isTextblock) return true
    let sections: string[]
    if (node.type.name === 'heading') {
      lastHeading = bodyText(node, position).text.replaceAll(nonProse, ' ')
        .trim().replace(/\s+/gu, ' ') || 'Untitled section'
      const level = Number(node.attrs.level)
      if (ending && level <= ending.level) ending = undefined
      if (endingHeadings.has(lastHeading.replace(/[: !?.]+$/u, '').toLowerCase())) {
        ending = { heading: lastHeading, level }
      }
      sections = ['Heading', `Heading (${lastHeading})`]
    }
    else {
      sections = lastHeading
        ? ['Body', 'Article body', `Body (${lastHeading})`, `Ending (${ending?.heading ?? lastHeading})`]
        : ['Introduction', 'Body', 'Article body']
    }
    const relevant = matches.filter(item => item.count > 0 && sections.includes(item.section))
    if (!relevant.length) return false
    const { text, offsets } = bodyText(node, position)
    for (const item of relevant) {
      for (const match of text.matchAll(item.pattern)) {
        const from = offsets[match.index]!.from
        const to = offsets[match.index + match[0].length - 1]!.to
        decorations.push(Decoration.inline(from, to, {
          class: 'rounded-sm bg-amber-200 text-amber-950 dark:bg-amber-800 dark:text-white',
          'data-banned-word': item.phrase,
        }))
        if (--item.count === 0) break
      }
    }
    return false
  })
  editor.view.dispatch(editor.state.tr
    .setMeta(highlightKey, DecorationSet.create(editor.state.doc, decorations))
    .setMeta('addToHistory', false))
}
