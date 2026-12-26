import { describe, expect, it } from 'vitest'
import { filterFacebookPages } from '../app/utils/facebookPages'

const pages = [
  { name: 'Local news', target_id: '100', metadata: {} },
  { name: 'Studio', target_id: '201', metadata: { business_portfolios: ['Business 1', 'Business 2'] } },
  { name: 'Shop', target_id: '202', metadata: { business_portfolios: ['Business 2'] } },
].map(page => ({ ...page, account_type: 'facebook_page', profile_url: null }))

describe('Facebook Page targets', () => {
  it('includes direct Pages and offers a shared Page under each portfolio', () => {
    expect(filterFacebookPages(pages, '', '')).toEqual(pages)
    expect(filterFacebookPages(pages, 'Business 1', '')).toEqual([pages[1]])
    expect(filterFacebookPages(pages, 'Business 2', '')).toEqual(pages.slice(1))
  })

  it('combines the portfolio filter with searches by name, ID or business', () => {
    expect(filterFacebookPages(pages, '', ' News ')).toEqual([pages[0]])
    expect(filterFacebookPages(pages, '', '202')).toEqual([pages[2]])
    expect(filterFacebookPages(pages, '', 'business 2')).toEqual(pages.slice(1))
    expect(filterFacebookPages(pages, 'Business 1', 'shop')).toEqual([])
  })
})
