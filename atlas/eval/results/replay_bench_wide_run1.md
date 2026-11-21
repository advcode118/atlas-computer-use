# Replay speed, dev3 (0 model calls)

| config | rows | pass | needs model | served by HTTP | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|
| warm | 66 | 66/66 | 8 | 0 | 1.02 | 1.51 | 3.25 |
| warm_http | 66 | 66/66 | 8 | 19 | 0.86 | 1.37 | 3.20 |
| warm_http_wide | 66 | 66/66 | 8 | 33 | 0.71 | 1.12 | 2.21 |

| config | same answer as warm | same grade as warm |
|---|---|---|
| warm | 74/74 | 74/74 |
| warm_http | 74/74 | 74/74 |
| warm_http_wide | 74/74 | 74/74 |

Compiled: 10/37 without the wide rules, 16/37 with them.

| task | round | served by | HTTP answer | browser answer | same | grade http/browser | http s | browser s |
|---|---|---|---|---|---|---|---|---|
| dev3_nav_mit_hamlet | 0 | exact_http | The Tragedy of Hamlet, Prince of Denmark | The Tragedy of Hamlet, Prince of Denmark | True | True/True | 0.91 | 3.36 |
| dev3_nav_mit_hamlet | 1 | exact_http | The Tragedy of Hamlet, Prince of Denmark | The Tragedy of Hamlet, Prince of Denmark | True | True/True | 0.98 | 3.31 |
| dev3_search_archlinux_nginx | 0 | exact_http | nginx 1.30.7-1 | nginx 1.30.7-1 | True | True/True | 1.22 | 2.37 |
| dev3_search_archlinux_nginx | 1 | exact_http | nginx 1.30.7-1 | nginx 1.30.7-1 | True | True/True | 1.14 | 2.26 |
| dev3_value_commonmark_028 | 0 | exact_http | 2017-08-01 | 2017-08-01 | True | True/True | 0.29 | 0.23 |
| dev3_value_commonmark_028 | 1 | exact_http | 2017-08-01 | 2017-08-01 | True | True/True | 0.30 | 0.23 |
| dev3_value_eso_vlt_at | 0 | exact_http | 1.8m | 1.8m | True | True/True | 0.51 | 0.96 |
| dev3_value_eso_vlt_at | 1 | exact_http | 1.8m | 1.8m | True | True/True | 0.44 | 0.70 |
| dev3_value_exif_gpsaltref | 0 | exact_http | 0x0005 | 0x0005 | True | True/True | 0.72 | 0.83 |
| dev3_value_exif_gpsaltref | 1 | exact_http | 0x0005 | 0x0005 | True | True/True | 0.73 | 0.57 |
| dev3_value_ffmpeg_codename | 0 | exact_http | Lorentz | Lorentz | True | True/True | 0.53 | 0.53 |
| dev3_value_ffmpeg_codename | 1 | exact_http | Lorentz | Lorentz | True | True/True | 0.53 | 0.52 |
| dev3_value_mslearn_decimal | 0 | exact_http | 28-29 digits | 28-29 digits | True | True/True | 0.53 | 1.03 |
| dev3_value_mslearn_decimal | 1 | exact_http | 28-29 digits | 28-29 digits | True | True/True | 0.35 | 0.81 |

HTTP, wide rows: n=14, median 0.53 s, mean 0.66 s, p90 1.14 s

warm browser, same rows: n=14, median 0.82 s, mean 1.27 s, p90 3.31 s
