<script setup lang="ts">
import {
  articleRouteForScope,
  resolveArticleScopeFromEntity,
  resolveArticleScopeFromQuery,
  type ArticleScope,
  type ScopedArticleLike,
} from '~/utils/articleScope'

const route = useRoute()
const router = useRouter()
const uiStore = useUiStore()
const { request } = useApiClient()

onMounted(async () => {
  const rawQuery = { ...route.query }
  let scope: ArticleScope | null = resolveArticleScopeFromQuery(rawQuery)

  if (!scope) {
    const articleId = Number(route.query.id)
    const routeSite = Number(route.query.website_id)
    const siteId = (Number.isSafeInteger(routeSite) && routeSite > 0 ? routeSite : null)
      ?? uiStore.selectedWebsiteId

    if (siteId && Number.isSafeInteger(articleId) && articleId > 0) {
      try {
        const article = await request<ScopedArticleLike>(
          `/api/v1/editorial/websites/${siteId}/articles/${articleId}`,
        )
        scope = resolveArticleScopeFromEntity(article)
      }
      catch {
        scope = 'website'
      }
    }
  }

  delete rawQuery.scope
  await router.replace({
    path: articleRouteForScope(scope ?? 'website'),
    query: rawQuery,
  })
})
</script>

<template>
  <div class="flex min-h-40 items-center justify-center text-sm text-slate-500">
    Opening blog workspace…
  </div>
</template>
