## Like for like: the 42 tasks spider can do without a person confirming

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas | 35/42 | 37.4 | 22.4 | 81.6 | 2.5 | 0.022 | 0.93 |
| spider | 21/42 | 57.1 | 57.0 | 91.8 | 10.2 | 0.040 | 1.69 |

Blocked, not scored: the 15 action tasks for both tools (a write or login needs a person to confirm it, and none was present), plus 3 form tasks for spider only, whose action spider marked as needing confirmation: quote_filter_form.

## Atlas on its 45 unblocked tasks

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas | 38/45 | 36.8 | 24.4 | 81.6 | 2.6 | 0.022 | 0.99 |

## By kind (unblocked tasks only)

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas, read | 23/27 | 37.5 | 22.4 | 91.1 | 2.4 | 0.018 | 0.50 |
| spider, read | 9/27 | 66.0 | 62.9 | 104.4 | 11.6 | 0.050 | 1.36 |
| Atlas, form | 15/18 | 35.8 | 24.6 | 81.6 | 2.9 | 0.027 | 0.49 |
| spider, form | 12/15 | 41.3 | 48.5 | 80.3 | 7.7 | 0.022 | 0.33 |
| Atlas, action | blocked | - | - | - | - | - | - |
| spider, action | blocked | - | - | - | - | - | - |

## By task shape (3 values each; seconds are per task)

| shape | kind | site | Atlas | Atlas s | Atlas $ | spider | spider s | spider $ |
|---|---|---|---|---|---|---|---|---|
| quote_page | read | quotes.toscrape.com | 3/3 | 77 / 7 / 9 | 0.019 | 3/3 | 54 / 26 / 32 | 0.042 |
| quote_author_place | read | quotes.toscrape.com | 3/3 | 16 / 4 / 7 | 0.016 | 3/3 | 65 / 61 / 64 | 0.075 |
| country_diff | read | www.scrapethissite.com | 3/3 | 81 / 22 / 19 | 0.068 | 0/3 | 104 / 38 / 32 | 0.254 |
| oscar_most_nominated | read | www.scrapethissite.com | 2/3 | 51 / 52 / 5 | 0.082 | 0/3 | 26 / 25 / 29 | 0.034 |
| laptop_price | read | webscraper.io | 3/3 | 108 / 10 / 12 | 0.039 | 0/3 | 54 / 75 / 110 | 0.465 |
| shop_extreme | read | webscraper.io | 0/3 | 51 / 54 / 77 | 0.140 | 0/3 | 76 / 61 / 71 | 0.130 |
| shop_count | read | webscraper.io | 3/3 | 44 / 5 / 49 | 0.076 | 0/3 | 78 / 51 / 78 | 0.064 |
| product_brand | read | automationexercise.com | 3/3 | 102 / 42 / 5 | 0.022 | 0/3 | 182 / 103 / 88 | 0.217 |
| old_price | read | demowebshop.tricentis.com | 3/3 | 91 / 6 / 6 | 0.034 | 3/3 | 63 / 60 / 73 | 0.075 |
| quote_filter_form | form | quotes.toscrape.com | 3/3 | 25 / 32 / 30 | 0.056 | blocked | - | - |
| hockey_best_year | form | www.scrapethissite.com | 0/3 | 77 / 86 / 82 | 0.169 | 3/3 | 46 / 10 / 6 | 0.044 |
| hockey_row_count | form | www.scrapethissite.com | 3/3 | 20 / 16 / 29 | 0.053 | 3/3 | 11 / 74 / 13 | 0.078 |
| shop_search_price | form | demowebshop.tricentis.com | 3/3 | 67 / 8 / 8 | 0.085 | 3/3 | 92 / 80 / 58 | 0.097 |
| shop_sort_first | form | demowebshop.tricentis.com | 3/3 | 24 / 22 / 19 | 0.087 | 0/3 | 56 / 56 / 49 | 0.078 |
| search_count | form | automationexercise.com | 3/3 | 76 / 11 / 11 | 0.042 | 3/3 | 50 / 7 / 11 | 0.036 |
| cart_two_items | action | demowebshop.tricentis.com | blocked | - | - | blocked | - | - |
| cart_quantity | action | demowebshop.tricentis.com | blocked | - | - | blocked | - | - |
| cart_sum | action | automationexercise.com | blocked | - | - | blocked | - | - |
| login_message | action | the-internet.herokuapp.com | blocked | - | - | blocked | - | - |
| login_then_read | action | quotes.toscrape.com | blocked | - | - | blocked | - | - |
