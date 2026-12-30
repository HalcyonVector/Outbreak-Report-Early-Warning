"""Benchmark bundles and append-only daily prediction commitments."""

import hashlib
import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path

from .benchmark import by_score, scores
from .pipeline import DAY, HORIZON, WHO_GAP, compatible, covered, target_for
from .store import canonical_json, utc_now


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_atomic(path, data, *, overwrite=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if overwrite:
                temporary.replace(path)
            else:
                os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def read_log(folder):
    previous = None
    for path in sorted((folder / "predictions").glob("*.json")):
        raw = path.read_bytes()
        entry = json.loads(raw)
        payload = entry["prediction"]
        if (raw != canonical_json(entry) or entry["sha256"] != digest(canonical_json(payload))
                or payload["previous_sha256"] != previous or path.stem != payload["as_of"]):
            raise ValueError(f"Invalid commitment chain at {path.name}")
        issued = datetime.fromisoformat(payload["issued_at"])
        if issued.utcoffset() is None or issued.utcoffset().total_seconds() != 0 or str(issued.date()) != path.stem:
            raise ValueError(f"Invalid UTC issue date at {path.name}")
        previous = entry["sha256"]
        yield entry


def commit_watchlist(folder, rows, model, source_health, model_sha256=None):
    issued = utc_now()
    day = issued.date().isoformat()
    entries = list(read_log(folder))
    path = folder / "predictions" / f"{day}.json"
    if entries and entries[-1]["prediction"]["as_of"] == day:
        return path
    if entries and entries[-1]["prediction"]["as_of"] > day:
        raise ValueError("The latest commitment is dated after today")
    if any(row["day"] != day for row in rows):
        raise ValueError("Live watchlists accept only today's UTC snapshots")
    ranked = sorted(zip(rows, scores(model, rows), strict=True), key=by_score)
    rankings = []
    for rank, (row, score) in enumerate(ranked[:10], start=1):
        rankings.append({"rank": rank, "score": round(score, 8), **{
            key: row[key] for key in ("event_id", "disease", "country", "admin1", "first_seen", "evidence")
        }})
    payload = {"schema": 1, "as_of": day, "issued_at": issued.isoformat(), "horizon_days": HORIZON.days,
               "model": model["name"], "model_sha256": model_sha256,
               "score_type": "heuristic" if model["name"] == "heuristic" else "model_probability",
               "previous_sha256": entries[-1]["sha256"] if entries else None, "candidates": len(ranked),
               "source_health": source_health, "rankings": rankings}
    entry = {"sha256": digest(canonical_json(payload)), "prediction": payload}
    write_atomic(path, canonical_json(entry), overwrite=False)
    return path


def score_watchlist(folder, report_index, intervals):
    entries = list(read_log(folder))
    today = utc_now().date()
    results = []
    for entry in entries:
        payload = entry["prediction"]
        day = date.fromisoformat(payload["as_of"])
        # Wait until the last forecast day is closed in UTC.
        mature = today > day + HORIZON and covered(intervals.get("who", ()), day + DAY, day + HORIZON)
        matches = []
        for row in payload["rankings"]:
            reports = report_index.get(("who", row["disease"], row["country"]), ())
            earlier = date.fromisoformat(row["first_seen"]) - WHO_GAP
            already_known = any(earlier <= report.date <= day
                                and compatible(row["admin1"], report.admin1) for report in reports)
            label = target_for(day, reports, row["admin1"], intervals.get("who", ())) if mature else {"value": None}
            if label["value"] == 1:
                label["lead_days"] = (date.fromisoformat(label["published"]) - day).days
            matches.append({"rank": row["rank"], "event_id": row["event_id"],
                            "outcome": {"value": None, "already_covered": True} if mature and already_known else label})
        eligible = [row for row in matches if row["outcome"]["value"] is not None]
        hits = sum(row["outcome"]["value"] for row in eligible)
        results.append({"day": str(day), "sha256": entry["sha256"], "mature": mature, "matches": matches,
                        "precision_at_10": hits / len(eligible) if eligible else None})
    result = {"scored_as_of": str(today), "days": results}
    write_atomic(folder / "scores.json", canonical_json(result))
    if entries:
        latest = entries[-1]
        latest_day = latest["prediction"]["as_of"]
        write_atomic(folder / "latest.json", canonical_json(latest))
        index = {"schema": 1, "horizon_days": HORIZON.days, "latest_day": latest_day,
                 "head_sha256": latest["sha256"], "predictions": len(entries),
                 "mature_predictions": sum(item["mature"] for item in results), "scored_as_of": str(today),
                 "latest": "latest.json", "scores": "scores.json",
                 "latest_commitment": f"predictions/{latest_day}.json"}
        write_atomic(folder / "index.json", canonical_json(index))
    return result


DATASET_CARD = """---
pretty_name: Outbreak Report Early Warning
task_categories:
- tabular-classification
configs:
- config_name: default
  data_files:
  - split: snapshots
    path: snapshots.jsonl
---

# Outbreak Report Early Warning

Daily event candidates scored against WHO Disease Outbreak News (DON) publication in the following 14 UTC days.
Each row contains the event ID, day, extracted disease and location, public evidence links, model features and
WHO/ECDC labels. A null label means the source did not have recorded coverage for the complete outcome window.
The available archives, method, dataset digest and coverage are recorded in `manifest.json`.

The dataset reflects publication and collection patterns. A zero label means no matching report was found in the
covered window. The benchmark is intended for research on publication timing. Evidence links point to third-party
publishers and their terms apply. This bundle contains derived features and links and excludes article bodies.
"""


def export_dataset(folder, rows, start, end, intervals):
    if not rows:
        raise ValueError("No event snapshots in the requested range")
    data = b"".join(canonical_json(row) for row in rows)
    manifest = {"schema": 1, "start": str(start), "end": str(end), "rows": len(rows),
                "known_who_labels": sum(row["who"]["value"] is not None for row in rows),
                "positive_who_labels": sum(row["who"]["value"] == 1 for row in rows),
                "known_ecdc_labels": sum(row["ecdc"]["value"] is not None for row in rows),
                "sha256": digest(data), "coverage": intervals}
    write_atomic(folder / "snapshots.jsonl", data)
    pilot_notes = (
        f"\n## Coverage of this export\n\n{manifest['rows']} daily event snapshots from {start} through {end}. "
        f"{manifest['positive_who_labels']} snapshots carry a positive WHO label. "
        f"{manifest['known_ecdc_labels']} snapshots have known ECDC labels. "
        "Snapshots of the same event can share one underlying report. See the manifest for source-specific dates.\n"
    )
    write_atomic(folder / "README.md", (DATASET_CARD + pilot_notes).encode())
    write_atomic(folder / "manifest.json", canonical_json(manifest))
    return manifest


def publish_dataset(folder, repo_id):
    from huggingface_hub import HfApi

    manifest = json.loads((folder / "manifest.json").read_bytes())
    if manifest["sha256"] != digest((folder / "snapshots.jsonl").read_bytes()):
        raise ValueError("Dataset files do not match the manifest digest")
    return HfApi().upload_folder(repo_id=repo_id, repo_type="dataset", folder_path=folder,
                                 allow_patterns=["README.md", "snapshots.jsonl", "manifest.json"],
                                 commit_message="Publish outbreak benchmark snapshots")
