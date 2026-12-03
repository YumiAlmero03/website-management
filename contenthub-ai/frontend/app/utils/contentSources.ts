import type { ContentSourceType, ContentSourceUsageMode } from '~/types/contentSources'

export const sourceTypes: Record<ContentSourceType, string> = {
  facebook: 'Facebook profile or page',
  instagram: 'Instagram profile',
  x: 'X / Twitter profile',
  threads: 'Threads profile',
  telegram: 'Telegram channel',
  youtube: 'YouTube channel',
  sports_schedule: 'Sports schedule',
  website_page: 'Website page',
  news_feed: 'News feed',
  rss_feed: 'RSS feed',
  manual_reference: 'Manual reference',
  custom: 'Custom',
}

export const sourceUsageModes: Record<ContentSourceUsageMode, string> = {
  share_original: 'Share original post',
  use_reference: 'Use as reference',
  summarize: 'Summarize information',
  extract_schedule: 'Extract sports schedules',
  generate_ideas: 'Generate original content ideas',
}
