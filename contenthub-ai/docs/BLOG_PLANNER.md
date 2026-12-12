# Blog Planner

Approving a Blog Planner topic in Editorial Planner automatically creates its article draft and starts background generation. The completed draft includes up to two inline AI-generated illustrations, placed in eligible article sections. Image generation uses the active default Gemini provider and Imagen; if image generation fails, the generated copy is saved as **Needs Review** with the failure reason. Approval does not publish the article. To generate or revise an article manually, open the approved topic in Articles and select **Generate with Gemini**. Choose CTA, FAQs, Conclusion, or Final Thoughts before starting. Conclusion is the default. The article workspace supplies the selected blog title and keywords. If its SEO title is blank or still matches the original topic title, the worker derives a keyword-first SEO title of up to 60 characters. A separately entered SEO title must already meet those requirements.

## Internal links and research

- The worker puts the verified homepage first, in the introduction, followed by one or two relevant pages or posts from the same site's Content Library. Each link uses distinct, descriptive anchor text. LocalAI evaluates the topic, search intent, approved keywords, candidate summaries, and anchor variations. The shortlist excludes rejected, removed, broken, and self-referencing records.
- If the worker cannot find enough relevant links, the topic and draft show **Needs Review**. Open **Required internal links** in Articles and select one or two suitable pages or blog posts. LocalAI evaluates the saved choices and suggests anchor text and placement. The administrator's replacements take precedence when LocalAI leaves an eligible choice out.
- Evergreen topics skip external retrieval and can still use existing draft references. For time-sensitive topics, the worker reuses verified website evidence and relevant, authorized Content Sources. It refreshes eligible sources at their configured interval, extracts short excerpts, and uses LocalAI to filter them. The generation record keeps original reference URLs, retrieval timestamps, and the compressed evidence.
- Sports previews and predictions require a verified fixture with the teams, league, and confirmed match date and time. The worker reuses enabled PBA and NBA schedule sources and supporting references. It reports unavailable details such as the venue, form, injuries, and published analysis. When the fixture or reliable current evidence is missing, the topic goes to **Needs Review** before Gemini. Predictions must be framed as analysis with uncertainty.

## Generation and review

The background worker completes title and keyword checks, LocalAI link relevance, and any required research before sending one structured Gemini request. The prompt includes the chosen titles, keyword set, search intent, compact website context, two or three approved destinations, research excerpts, writing rules, and the selected ending. The response contains both titles, a meta description, a suggested slug, the full Markdown article, and references used. A word-count-based response budget gives longer articles more room.

Python validates the saved Markdown and metadata. The article must have at least 300 words and one introductory paragraph of at most 100 words. Use the primary keyword once in the introduction, start sections at H2, include an H3, use one or two short paragraphs per heading, and keep prose sentences under 20 words. Primary and supporting keywords must read naturally, must never appear in bold, and may appear only once in a paragraph. The final section must match the selected ending. The internal link limit applies to links within the website.

When validation fails, Articles displays the exact issues and saves any usable first-pass Markdown as **Needs Review**. Edit and run **SEO checks** to check the current draft, or confirm **Fix with AI** to authorize one additional request. If a correction fails review, the existing text remains available. Approval rechecks that the required links are still eligible and that the saved article follows the writing rules.

The worker reuses existing drafts, guards concurrent requests, and records attempted Gemini generation calls and provider-reported usage. Preflight and quota deferrals consume zero generation requests. If a worker stops after dispatch begins, the attempt requires review before another request. No automatic paid fallback is used.

For Medium-backed drafts, set **Article length** on the Editorial Medium to a word range such as 300–500. Leave both fields blank to use the default length. The generator checks the resulting article against the saved range before accepting it. Medium backlink posts use the designated approved link. Random posts follow their source-sharing rules.

## Banned words and phrases

Open **Settings → Banned Words & Phrases** to search, add, edit, enable, disable, or delete entries. Bulk import uses one entry per line. Duplicate entries are recognized after case and whitespace normalization. Disabling an entry keeps it in the list for later use.

The global list applies to Blog Planner drafts, Editorial articles, and social copy. Active entries go into the existing generation prompt. Python checks visible titles, descriptions, headings, and prose. Link labels count as prose. URL destinations, code, and recognized technical identifiers are exempt.

A primary keyword conflict stops article generation before Gemini. Blog Planner also checks the selected titles because those titles must be preserved in the response. Review the phrase, section, and count in Articles or the social draft. Edit the copy and rerun **SEO checks** for an article, or use **Fix with AI** to authorize a correction. The check does not add a Gemini request or automatically regenerate a draft.
