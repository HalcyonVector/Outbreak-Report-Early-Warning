# Pilot benchmark

The December 30, 2026 run backfilled 3,217 WHO DON records from the archive queried from January 1996. The dataset contains 186 dated candidate snapshots from March 2024 through December 15, 2026. Fourteen snapshots matched one distinct DON in their 14-day outcome windows. The early signals in this export are 22 CDC HAN notices. ECDC supplies a secondary label where the entire outcome window was covered. [WHO DON](https://www.who.int/emergencies/disease-outbreak-news) · [CDC HAN archive](https://www.cdc.gov/han/php/notices/index.html) · [ECDC public health events](https://www.ecdc.europa.eu/en/public-health-events)

| Test fold | Candidate snapshots | Positive snapshots | Heuristic average precision | Weekly precision@10 | Weekly recall@10 | Distinct reports detected |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2025 | 42 | 14 | 0.320 | 16.7% | 2.1% | 1 |
| 2026 through December 15 | 12 | 0 | — | 0% | 0% | 0 |

The one detected report concerned measles in the United States. The first top-10 alert in the replay was March 7, 2025, 20 days before WHO published on March 27. The first alert inside the 14-day scoring window was March 13. The 2025 fold had 28 top-10 alert days without a matching publication inside 14 days. Some of those alerts can refer to real outbreaks or to events published outside the forecast window. [CDC notice](https://www.cdc.gov/han/php/notices/han00522.html) · [WHO report](https://www.who.int/emergencies/disease-outbreak-news/item/2025-DON561)

The measured lead comes from a single archived event. The pilot has too few detections to compare regions or diseases. The 2025 training period contained no DON-positive snapshots. Logistic regression and LightGBM fit the 2026 fold, which contained no held-out positives. ECDC pretraining had insufficient labeled training data in both folds.

The [22-notice extraction review](han-pilot.jsonl) is a single-reviewer pilot produced from the available titles and snippets. It yielded 77.8% precision and 100% recall for disease-country pairs. The pilot covers a single English-language source and provides no annotated case counts, death counts, or administrative areas. The 300-document review milestone remains open.

Local outputs are in `build/dataset/`, `build/backtest.json`, and `build/watchlist/`. The source receipts recorded a GDELT rate limit, missing ReliefWeb approval, partial ECDC weekly PDF coverage, and Africa CDC download failures. The IDSP collector returned zero eligible signals in the sampled window under its verified availability rules.
