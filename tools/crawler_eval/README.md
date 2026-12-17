# Static HTML extraction replay

From a checkout containing commit `2019ffa5ff69fb7015be48a41cf97b5cd29e5842`, run

```sh
(cd apps/api && uv sync --frozen --extra dev)
sh tools/crawler_eval/run.sh
sh tools/crawler_eval/run.sh --campus
```

The last command also requests the [NCU](https://www.ncu.edu.tw/)
and [CSIE](https://www.csie.ncu.edu.tw/) public homepages once after checking
robots.txt. Content changes over time. The script prints SHA-256 digests
of decoded HTML and never saves the public pages. The historical extractor
loads from the pinned commit. Comparison packages run in uv's overlay.

## Observations

Apple Silicon, Python 3.13.12, BeautifulSoup 4.15.0, lxml 6.2.1.
Median milliseconds of 21 calls after one warm-up on each identical input.
The first two columns include title, body cleaning, link resolution and
deduplication. The last three separately measure only DOM construction and
raw href extraction using lxml, Selectolax 1.0.2 Lexbor and
[Scrapy's selector library](https://docs.scrapy.org/en/latest/topics/selectors.html)
Parsel 1.12.1.

| Page | Previous | Direct lxml | lxml DOM | Lexbor DOM | Parsel DOM |
|---|---:|---:|---:|---:|---:|
| 100 articles + menu | 7.077 | 2.904 | 0.238 | 0.089 | 0.262 |
| 100 articles in main | 5.680 | 1.633 | 0.119 | 0.061 | 0.140 |
| Short Chinese page | 0.169 | 0.038 | 0.006 | 0.007 | 0.008 |
| NCU (25fca235a36b) | 14.882 | 3.301 | 0.757 | 0.405 | 0.852 |
| CSIE (722c4d2b8bf7) | 8.746 | 2.197 | 0.321 | 0.136 | 0.373 |

The synthetic checks look for late headlines and article content, exclude
hidden labels, and preserve short Chinese text. The old extractor passed
one of three, the new one passed all three. NCU and CSIE retained 63 and
31 unique links each by count. Text length rose from 915 to 963 and 75 to
92 characters respectively. Length alone cannot measure relevance.

Direct lxml uses the existing dependency. Lexbor won four DOM comparisons,
but its measured advantage on campus pages was below 0.4 ms and excludes
the rest of extraction. Keep it experimental until full pipeline gains and
output parity justify another native package. This is a CPU microbenchmark.
It excludes network, politeness delays, JavaScript rendering, indexing and
answer quality. CSIE still falls below the 200-character render threshold.
The runtime continues to use the existing pinned HTTP transport.
