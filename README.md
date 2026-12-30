# Outbreak Report Early Warning

This backend ranks open events by whether the World Health Organization will publish a Disease Outbreak News (DON) report about them in the following 14 days. It measures the lead time of ranked alerts against the actual publication dates. WHO describes DON as a selected record of events it makes public. [Project spec](SPEC.md) · [WHO Disease Outbreak News](https://www.who.int/emergencies/disease-outbreak-news)

HealthMap, WHO EIOS, and BlueDot already monitor open-source outbreak signals. This project focuses on a reproducible DON benchmark and a dated, hashed prediction record. [HealthMap](https://www.healthmap.org/about/) · [WHO EIOS](https://www.who.int/initiatives/eios/) · [BlueDot](https://bluedot.global/)

The [pilot benchmark](benchmark/README.md) records the verified local run, its available coverage, and its extraction review.

[Public pilot dataset](https://huggingface.co/datasets/Sagnik606/outbreak-report-early-warning) · [Public watchlist index](https://halcyonvector.github.io/Outbreak-Report-Early-Warning/index.json)

## Run locally

Use Python 3.12 or newer. Run the examples in the activated environment.

```sh
python -m pip install -e '.[models,dev]'
outbreak collect --start 1996-01-01 --end 2026-12-29 who
outbreak collect --start 2024-03-01 --end 2026-12-29 cdc_han
outbreak collect --start 2026-08-01 --end 2026-10-16 ecdc
outbreak collect --start 2026-12-01 --end 2026-12-29 gdelt
outbreak collect --start 2026-09-01 --end 2026-09-30 idsp africa_cdc
outbreak collect --start 2020-01-01 --end 2026-12-29 world_bank
outbreak status
outbreak export --start 2024-03-01 --end 2026-12-15
outbreak backtest --start 2024-03-01 --end 2026-12-15 --test-year 2025 2026
```

Replace the sample dates with the study period. Options such as `--db` go before the subcommand. Collector failures are recorded per source and return a nonzero exit code. Partial records are retained. Set `OUTBREAK_USER_AGENT` to a project identifier and contact address for recurring collection.

| Source | Availability and role |
| --- | --- |
| WHO DON | Primary outcome. The collector pages the published API archive from 1996. [WHO API](https://www.who.int/api/news/diseaseoutbreaknews?$top=1) |
| GDELT DOC | Recent signals. Bounded disease queries retain title, link, language, source domain, and first-indexed date. The DOC source is rolling and responses can reach the result cap. [GDELT DOC documentation](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/) |
| ReliefWeb | Signals dated by the platform's report creation time. Set `RELIEFWEB_APPNAME` to an approved value. [ReliefWeb API](https://apidoc.reliefweb.int/) |
| ECDC CDTR and public health events | Secondary outcome. Weekly topics come from PDFs and daily event headlines come from the successor feed. The archive states that the weekly series ended in October 2026. [CDTR archive](https://www.ecdc.europa.eu/en/publications-and-data/monitoring/weekly-threats-reports) · [Public health events](https://www.ecdc.europa.eu/en/public-health-events) |
| India IDSP | Country/state signals from report tables. Timestamped upload links use the later of the upload date and server `Last-Modified`. Older reports can be imported when their public availability is verified. [IDSP reports](https://ncdc.mohfw.gov.in/includes/WeeklyOutbreaks.php) |
| CDC HAN and Africa CDC | Additional signals. CDC HAN uses dated notices. Africa CDC uses available dated report links. [CDC HAN archive](https://www.cdc.gov/han/php/notices/index.html) · [Africa CDC weekly archive](https://africacdc.org/thematic-area/surveillance-and-disease-intelligence/africa-cdc-weekly-event-based-surveillance/) |
| World Bank | Health-system features use vintages as first observed by this pipeline. A two-year lag applies to indicator reference years. Historical snapshots can have missing values. Geography summaries use World Bank regions. [Indicators API](https://datahelpdesk.worldbank.org/knowledgebase/articles/889392) |

The adjacent Open Gov Data Layer can provide historical metadata through `outbreak import archive.jsonl`. The importer accepts its `record_id`, `source`, `native_id`, `published_at`, `fetched_at`, `source_url`, `raw_sha256`, `license` and `payload` envelope. The payload needs `title` and `url`, and can include `snippet`, `country`, `admin1`, `language`, `publisher` and verified `available_at`. Native project JSONL uses `published` and `available` dates. For a fully observed import, `--covered SOURCE YYYY-MM-DD YYYY-MM-DD` records the source coverage assertion. The SQLite adapter lets this backend run independently of the shared service.

## Benchmark method

- The extractor uses disease aliases across eight languages, ISO country codes, and Indian states where identifiable. It links signals by disease, geography and a rolling 21-day event gap, with character-vector similarity for ambiguous geography. Tracking parameters and near-identical syndicated headlines are deduplicated in feature windows.
- Snapshot features use evidence available through the snapshot date. The archive replay uses the best available public source timestamp. It can include historical titles or excerpts revised before collection, so the public prospective log is a separate measure of actual lead time.
- A DON published on days 1 through 14 after a snapshot is the target. A 60-day disease and location rule and explicit update markers suppress likely follow-up reports. Broad regional titles and new episodes of the same disease and country can be hard to match. A label remains unknown when successful collection receipts do not span the full closed outcome window.
- The backtest uses expanding annual training folds and drops training snapshots whose 14-day outcome window reaches the test year. It reports average precision, weekly precision and recall at 10, and median lead time for distinct matched reports. Lead starts on the event's first top-10 day in the held-out fold once a top-10 alert matches within the 14-day window. Precision uses the alerts actually issued. Recall uses the extractable new DON reports in eligible forecast windows, including those without a candidate. Intervals use bootstrap resampling of weeks or detected reports as appropriate. The unmatched-alert review includes evidence links for retrospective adjudication.
- The heuristic is a ranking score. Logistic regression and LightGBM estimate probabilities. The transfer model initializes a LightGBM booster on available ECDC labels and continues training on DON labels. Annual folds record insufficient labels when a model cannot fit.

`outbreak review-sample` creates a blind queue of up to 300 documents stratified by source and language. Review the title, snippet and supplied geographic metadata, set `reviewer` to an identifier, and replace `mentions: null` with an array. Enter ISO3 country, the canonical disease key from `outbreak/extract.py`, and any attributable `admin1`, `cases`, `deaths`, and `unusual` fields. Use `[]` for a reviewed document with no extractable pair. Run `outbreak review-score build/review.jsonl` to measure annotation agreement. A review queue is generated from available documents and may have fewer than 300.

## Prediction log and dataset publication

`outbreak daily` refreshes the public sources, records the current UTC day's rankings in `build/watchlist/predictions/`, and updates `latest.json` and `scores.json`. It requires a current WHO refresh and at least one successful signal collection. Missing sources are recorded in each commitment. The default is the heuristic. Use `outbreak train` and `--model-file` to run a trusted local model trained before the forecast date. `outbreak verify-log` verifies the SHA-256 commitments and their chain. A local hash establishes integrity, and the public Git history supplies an external timestamp when the workflow is deployed.

The scheduled workflow writes JSON data to the `watchlist-data` branch and deploys those files to GitHub Pages. Enable GitHub Actions as the Pages source and set the repository variable `OUTBREAK_PUBLISH_PAGES=true` to activate it. A manual run with `refresh=false` redeploys the committed snapshot. Repository cache is used for source metadata, and Git preserves the public commitments across cache loss. [GitHub Pages custom workflows](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)

| Endpoint | Contents |
| --- | --- |
| [`index.json`](https://halcyonvector.github.io/Outbreak-Report-Early-Warning/index.json) | Latest forecast date, head digest, scoring date and links to the current data files |
| [`latest.json`](https://halcyonvector.github.io/Outbreak-Report-Early-Warning/latest.json) | Most recent verified forecast and source status |
| [`scores.json`](https://halcyonvector.github.io/Outbreak-Report-Early-Warning/scores.json) | Outcomes for matured commitments and pending status for newer forecasts |
| `predictions/YYYY-MM-DD.json` | Dated commitment with the previous commitment digest |

`outbreak export` creates `snapshots.jsonl`, a coverage and digest manifest, and a Hugging Face dataset card. Install `.[publish]`, authenticate to Hugging Face, and use `outbreak publish OWNER/DATASET` to upload to an existing dataset repository. [Hugging Face Hub upload documentation](https://huggingface.co/docs/huggingface_hub/guides/upload)
