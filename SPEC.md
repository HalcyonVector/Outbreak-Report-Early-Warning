# Outbreak Report Early Warning

*(working name in chat: Outbreak Lead Time)*

WHO's Disease Outbreak News (DON) is the official public record of serious outbreaks, but it is published days to weeks after the first signals appear in news, national bulletins and humanitarian reports. This project detects emerging outbreak events from those earlier signals, and ranks them each day by **how likely they are to become a WHO DON report in the next 14 days**. The headline is measured lead time: how many days earlier the system flagged events that WHO later reported.

Depends on the Open Gov Data Layer metadata envelope. This project also includes a standalone collector and SQLite store for local operation. See the [backend README](README.md) for the import contract.

## Honest positioning

- Highest risk of the four ideas: positive labels are rare (tens of DON reports per year, many of them updates on the same event).
- Event-based surveillance from news already exists (HealthMap, EIOS, BlueDot). The new part is an **open, reproducible benchmark** with WHO DON as the label, plus a live, hashed prediction log. Cite the prior systems in the README.

## Data sources

| Source | Role | Access |
|---|---|---|
| **WHO Disease Outbreak News** | Labels | WHO API: `who.int/api/news/diseaseoutbreaknews` (OData-style JSON). Backfill all reports since 1996 |
| **GDELT** (DOC API / GKG) | Early news signal, multilingual | Free. Query by disease keywords; store only matching articles' metadata. **Do not** download full GDELT dumps |
| **ReliefWeb API** | Humanitarian situation reports, often early in low-income settings | Free API (register an app name) |
| **ECDC Communicable Disease Threats Report** | Weekly expert summary, a second, more frequent label | Weekly PDFs; parse with the data layer's PDF parser |
| **India IDSP weekly outbreak reports** | India-specific early signal, nice local angle | Weekly PDFs from IDSP; parse tables |
| **Africa CDC weekly bulletins**, **CDC HAN** | Additional official signals | Verify access |
| ProMED | Classic source but now largely subscription; **exclude** unless free access is confirmed |

## Pipeline

1. **Ingest and filter:** daily pull of documents mentioning a curated disease lexicon (WHO priority pathogens + common outbreak terms in ~8 languages). Keep title, snippet, URL, source, language, date, and extracted country.
2. **Information extraction:** disease, location (country, admin1), case/death counts, "novel/unusual" cues. Start with a small instruction-tuned model or spaCy + rules; evaluate on 300 hand-labeled documents.
3. **Event clustering:** group documents into events by (disease, location, time window) with embedding similarity to merge variants. Each event gets a daily feature snapshot.
4. **Labels:**
   - Primary: event matched to a WHO DON report (disease + country + date within window) published within 14 days after the snapshot.
   - Secondary: mentioned in ECDC CDTR within 14 days (more positives, good for pretraining).
   - Exclude events already covered by an earlier DON (those are updates, not new detections).

## ML task

Daily ranking of open events by P(new DON within 14 days).

- **Features:** document volume and growth rate, number of distinct sources and languages, presence in official sources (ReliefWeb, IDSP, Africa CDC), disease priority tier, case/death counts and growth, country health-system indicators (World Bank, free), whether the disease is unusual for that country/season, past DON frequency for that country.
- **Models:** heuristic score baseline (volume growth x disease priority), logistic regression, LightGBM, with ECDC-label pretraining then DON fine-tuning.
- **Eval:** time-based split by year. Metrics: precision@10 and recall@10 per week, average precision, and **median lead time** (days between first rank-in-top-10 and DON publication) for true positives. Report false positives honestly; many will be real outbreaks WHO chose not to publish, which is a finding in itself.

## Outputs

- Open benchmark dataset (events, features, labels) on Hugging Face.
- Lead-time analysis write-up: which regions and diseases get reported late.
- Live daily watchlist on GitHub Pages with hashed, pre-registered rankings, scored automatically.

## Milestones

1. **Week 1:** WHO DON backfill + parsing; GDELT and ReliefWeb collectors with disease lexicon.
2. **Week 2:** extraction + event clustering; label matching; 300-document gold set.
3. **Week 3:** baselines and LightGBM; backtest by year; lead-time numbers.
4. **Week 4:** ECDC / IDSP PDF parsers, live watchlist.

## Pitfalls

- Label sparsity: lean on the ECDC secondary label and be explicit about confidence intervals.
- GDELT duplicates and syndicated articles inflate volume; dedupe by URL and near-duplicate text.
- Don't frame any output as medical or public health advice; it's a research benchmark.

## Backend integration

- The watchlist is published as JSON for the existing frontend to consume. Daily predictions, their hashes, and subsequent scoring are available as separate backend endpoints on the data deployment.
- ECDC retired the weekly report in October 2026. Use the [CDTR archive](https://www.ecdc.europa.eu/en/publications-and-data/monitoring/weekly-threats-reports) for historical labels and [Public health events](https://www.ecdc.europa.eu/en/public-health-events) for the daily series. Retain the source coverage with each benchmark export.
- Use confirmed public availability dates for historical signals. Leave labels unknown when a source's 14-day outcome window is incomplete.
- The published watchlist includes a versioned JSON index with the latest forecast date, head digest, matured forecast count, and links to the ranking and scoring files. Publish one immutable commitment per UTC date. A failed refresh leaves the last successful deployment available, with its original forecast date visible.
- Publish the pilot data bundle and a SHA-256 manifest to [Hugging Face](https://huggingface.co/datasets/Sagnik606/outbreak-report-early-warning). Publish the watchlist index and dated commitments to [GitHub Pages](https://halcyonvector.github.io/Outbreak-Report-Early-Warning/index.json).
