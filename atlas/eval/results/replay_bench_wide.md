# Replay speed, dev3 (0 model calls)

| config | rows | pass | needs model | served by HTTP | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|
| warm | 66 | 66/66 | 8 | 0 | 1.02 | 1.55 | 3.34 |
| warm_http | 66 | 66/66 | 8 | 20 | 0.84 | 1.35 | 2.95 |
| warm_http_wide | 66 | 66/66 | 8 | 36 | 0.72 | 1.11 | 2.56 |

| config | same answer as warm | same grade as warm |
|---|---|---|
| warm | 74/74 | 74/74 |
| warm_http | 74/74 | 74/74 |
| warm_http_wide | 74/74 | 74/74 |

Compiled: 10/37 without the wide rules, 18/37 with them.

| task | round | served by | HTTP answer | browser answer | same | grade http/browser | http s | browser s |
|---|---|---|---|---|---|---|---|---|
| dev3_nav_mit_hamlet | 0 | exact_http | The Tragedy of Hamlet, Prince of Denmark | The Tragedy of Hamlet, Prince of Denmark | True | True/True | 0.92 | 3.69 |
| dev3_nav_mit_hamlet | 1 | exact_http | The Tragedy of Hamlet, Prince of Denmark | The Tragedy of Hamlet, Prince of Denmark | True | True/True | 1.16 | 3.32 |
| dev3_search_archlinux_nginx | 0 | exact_http | nginx 1.30.7-1 | nginx 1.30.7-1 | True | True/True | 1.05 | 2.33 |
| dev3_search_archlinux_nginx | 1 | exact_http | nginx 1.30.7-1 | nginx 1.30.7-1 | True | True/True | 1.00 | 2.23 |
| dev3_value_commonmark_028 | 0 | exact_http | 2017-08-01 | 2017-08-01 | True | True/True | 0.33 | 0.23 |
| dev3_value_commonmark_028 | 1 | exact_http | 2017-08-01 | 2017-08-01 | True | True/True | 0.31 | 0.22 |
| dev3_value_eso_vlt_at | 0 | exact_http | 1.8m | 1.8m | True | True/True | 0.45 | 0.73 |
| dev3_value_eso_vlt_at | 1 | exact_http | 1.8m | 1.8m | True | True/True | 0.43 | 0.67 |
| dev3_value_exif_gpsaltref | 0 | exact_http | 0x0005 | 0x0005 | True | True/True | 0.75 | 0.86 |
| dev3_value_exif_gpsaltref | 1 | exact_http | 0x0005 | 0x0005 | True | True/True | 0.72 | 0.61 |
| dev3_value_ffmpeg_codename | 0 | exact_http | Lorentz | Lorentz | True | True/True | 0.54 | 0.59 |
| dev3_value_ffmpeg_codename | 1 | exact_http | Lorentz | Lorentz | True | True/True | 0.56 | 0.51 |
| dev3_value_khronos_gl46 | 0 | exact_http | July 31, 2017 | July 31, 2017 | True | True/True | 0.80 | 2.18 |
| dev3_value_khronos_gl46 | 1 | exact_http | July 31, 2017 | July 31, 2017 | True | True/True | 0.83 | 2.13 |
| dev3_value_mslearn_decimal | 0 | exact_http | 28-29 digits | 28-29 digits | True | True/True | 0.44 | 1.03 |
| dev3_value_mslearn_decimal | 1 | exact_http | 28-29 digits | 28-29 digits | True | True/True | 0.34 | 0.90 |

HTTP, wide rows: n=16, median 0.64 s, mean 0.66 s, p90 1.05 s

warm browser, same rows: n=16, median 0.88 s, mean 1.39 s, p90 3.32 s
