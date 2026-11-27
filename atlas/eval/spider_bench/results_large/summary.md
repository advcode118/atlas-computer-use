## Overall

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas | 45/60 | 40.3 | 35.8 | 81.6 | 2.9 | 0.026 | 1.56 |
| spider | 21/60 | 55.4 | 53.5 | 94.0 | 10.7 | 0.045 | 2.68 |

## By kind

| | correct | mean s | median s | p90 s | calls/task | $/task | $ total |
|---|---|---|---|---|---|---|---|
| Atlas, read | 23/27 | 37.5 | 22.4 | 91.1 | 2.4 | 0.018 | 0.50 |
| spider, read | 9/27 | 66.0 | 62.9 | 104.4 | 11.6 | 0.050 | 1.36 |
| Atlas, form | 15/18 | 35.8 | 24.6 | 81.6 | 2.9 | 0.027 | 0.49 |
| spider, form | 12/18 | 43.2 | 50.6 | 80.3 | 7.8 | 0.021 | 0.39 |
| Atlas, action | 7/15 | 50.7 | 49.4 | 67.1 | 3.9 | 0.038 | 0.57 |
| spider, action | 0/15 | 51.1 | 40.8 | 94.0 | 12.4 | 0.062 | 0.93 |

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
| quote_filter_form | form | quotes.toscrape.com | 3/3 | 25 / 32 / 30 | 0.056 | 0/3 | 51 / 55 / 53 | 0.054 |
| hockey_best_year | form | www.scrapethissite.com | 0/3 | 77 / 86 / 82 | 0.169 | 3/3 | 46 / 10 / 6 | 0.044 |
| hockey_row_count | form | www.scrapethissite.com | 3/3 | 20 / 16 / 29 | 0.053 | 3/3 | 11 / 74 / 13 | 0.078 |
| shop_search_price | form | demowebshop.tricentis.com | 3/3 | 67 / 8 / 8 | 0.085 | 3/3 | 92 / 80 / 58 | 0.097 |
| shop_sort_first | form | demowebshop.tricentis.com | 3/3 | 24 / 22 / 19 | 0.087 | 0/3 | 56 / 56 / 49 | 0.078 |
| search_count | form | automationexercise.com | 3/3 | 76 / 11 / 11 | 0.042 | 3/3 | 50 / 7 / 11 | 0.036 |
| cart_two_items | action | demowebshop.tricentis.com | 1/3 | 31 / 66 / 67 | 0.186 | 0/3 | 35 / 37 / 44 | 0.122 |
| cart_quantity | action | demowebshop.tricentis.com | 2/3 | 59 / 61 / 13 | 0.145 | 0/3 | 32 / 27 / 41 | 0.105 |
| cart_sum | action | automationexercise.com | 3/3 | 32 / 40 / 64 | 0.075 | 0/3 | 82 / 123 / 94 | 0.622 |
| login_message | action | the-internet.herokuapp.com | 1/3 | 103 / 51 / 49 | 0.072 | 0/3 | 30 / 41 / 72 | 0.050 |
| login_then_read | action | quotes.toscrape.com | 0/3 | 40 / 44 / 39 | 0.096 | 0/3 | 30 / 37 / 41 | 0.035 |
