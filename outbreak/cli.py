"""Commands for source collection, benchmark construction and daily operations."""

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from .benchmark import MODELS, backtest, fit
from .collect import run_collection
from .pipeline import HORIZON, build_snapshots, covered, reports
from .publish import (
    commit_watchlist,
    export_dataset,
    publish_dataset,
    read_log,
    score_watchlist,
    write_atomic,
)
from .review import sample_for_review, score_review
from .store import (
    LABELS,
    SIGNALS,
    Document,
    canonical_json,
    coverage,
    database,
    documents,
    record_collection,
    store_documents,
    utc_now,
)

SOURCES = tuple(sorted(LABELS | SIGNALS | {"world_bank"}))


def dates(parser, *, required=True):
    parser.add_argument("--start", type=date.fromisoformat, required=required)
    parser.add_argument("--end", type=date.fromisoformat, required=required)


def settings():
    parser = argparse.ArgumentParser(prog="outbreak", description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/outbreak.sqlite3"))
    sub = parser.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("collect", help="Fetch bounded publisher metadata")
    dates(collect)
    collect.add_argument("sources", nargs="+", choices=SOURCES)
    import_ = sub.add_parser("import", help="Import normalized JSONL or Open Gov Data Layer envelopes")
    import_.add_argument("file", type=Path)
    import_.add_argument("--covered", nargs=3, metavar=("SOURCE", "START", "END"))
    sub.add_parser("status", help="Show stored documents and collection receipts")
    dataset = sub.add_parser("export", help="Write a benchmark dataset bundle")
    dates(dataset)
    dataset.add_argument("--output", type=Path, default=Path("build/dataset"))
    evaluate = sub.add_parser("backtest", help="Compare models in expanding annual folds")
    dates(evaluate)
    evaluate.add_argument("--test-year", type=int, nargs="+", required=True)
    evaluate.add_argument("--model", choices=MODELS, nargs="+", default=MODELS)
    evaluate.add_argument("--output", type=Path, default=Path("build/backtest.json"))
    train = sub.add_parser("train", help="Train a model on matured labels before a cutoff")
    dates(train)
    train.add_argument("--model", choices=MODELS[1:], required=True)
    train.add_argument("--output", type=Path, required=True)
    for command in ("watchlist", "score", "verify-log", "daily"):
        current = sub.add_parser(command)
        current.add_argument("--output", type=Path, default=Path("build/watchlist"))
        if command in {"watchlist", "daily"}:
            current.add_argument("--model-file", type=Path)
        if command == "daily":
            current.add_argument("--signals", nargs="+", choices=sorted(SIGNALS), default=sorted(SIGNALS))
    sample = sub.add_parser("review-sample", help="Create a blind extraction review queue")
    sample.add_argument("--size", type=int, default=300)
    sample.add_argument("--include-labels", action="store_true")
    sample.add_argument("--output", type=Path, default=Path("build/review.jsonl"))
    review = sub.add_parser("review-score", help="Score completed extraction annotations")
    review.add_argument("file", type=Path)
    publish = sub.add_parser("publish", help="Upload an exported bundle to an existing Hugging Face dataset")
    publish.add_argument("repo_id")
    publish.add_argument("--input", type=Path, default=Path("build/dataset"))
    return parser


def coverage_rows(db):
    return [dict(zip(("source", "start", "end", "fetched_at", "status", "count", "detail"), row, strict=True))
            for row in db.execute("SELECT source,start,end,fetched_at,status,count,detail FROM collections ORDER BY id")]


def indicator_rows(db):
    values = defaultdict(list)
    for country, year, indicator, known, value in db.execute(
        "SELECT country,year,indicator,available,value FROM indicators ORDER BY country,year,available"
    ):
        values[country].append((year, indicator, date.fromisoformat(known), value))
    return values


def parse_import(row):
    if "record_id" not in row:
        return Document.from_dict(row)
    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    published = date.fromisoformat(row["published_at"][:10])
    available = date.fromisoformat(payload["available_at"][:10]) if payload.get("available_at") else max(
        published, date.fromisoformat(row["fetched_at"][:10]))
    return Document(row["source"], row["native_id"], published, available, payload["url"], payload["title"],
                    snippet=payload.get("snippet", "")[:420], country=payload.get("country", ""),
                    admin1=payload.get("admin1", ""), publisher=payload.get("publisher", ""),
                    language=payload.get("language", "und"), fetched_at=row["fetched_at"],
                    source_url=row["source_url"], raw_sha256=row["raw_sha256"], license=row["license"])


def import_rows(db, path, declared_coverage):
    with path.open(encoding="utf-8-sig") as stream:
        count = store_documents(db, (parse_import(json.loads(line)) for line in stream if line.strip()))
    if declared_coverage:
        source, start_text, end_text = declared_coverage
        start, end = date.fromisoformat(start_text), date.fromisoformat(end_text)
        if source not in LABELS | SIGNALS or end < start or end > utc_now().date():
            raise ValueError("Import coverage needs a supported source and an ordered, nonfuture range")
        record_collection(db, source, start, end, "ok", count, "Coverage declared by importer")
    return {"inserted": count}


def operational_model(path, day):
    if path is None:
        return {"name": "heuristic"}, None
    from io import BytesIO

    import joblib

    raw = path.read_bytes()
    model = joblib.load(BytesIO(raw))
    if date.fromisoformat(model["trained_as_of"]) >= day:
        raise ValueError("Live model training cutoff must precede the prediction date")
    return model, hashlib.sha256(raw).hexdigest()


def live_command(db, args, source_health):
    day = utc_now().date()
    source_documents = documents(db)
    intervals = coverage(db, closed_labels=False)
    if not covered(intervals.get("who", ()), day - timedelta(days=21), day):
        raise ValueError("Live ranking needs a successful WHO refresh through today with 21 days of lookback")
    if not any(covered(intervals.get(source, ()), day, day) for source in SIGNALS):
        raise ValueError("Live ranking needs at least one successful signal collector today")
    model, model_hash = operational_model(args.model_file, day)
    snapshots = list(build_snapshots(source_documents, day, day, intervals, indicator_rows(db), with_labels=False))
    path = commit_watchlist(args.output, snapshots, model, source_health, model_hash)
    score_watchlist(args.output, reports(source_documents), coverage(db))
    return {"prediction": str(path), "source_health": source_health}


def execute(args):
    command = args.command
    if command == "verify-log":
        entries = list(read_log(args.output))
        return {"verified": len(entries), "head_sha256": entries[-1]["sha256"] if entries else None}, 0
    if command == "publish":
        result = publish_dataset(args.input, args.repo_id)
        return {"commit": result.commit_url}, 0
    if hasattr(args, "start") and (args.end < args.start or args.end > utc_now().date()):
        raise ValueError("Dates must be ordered and cannot extend beyond today UTC")
    with database(args.db) as db:
        if command == "collect":
            result = run_collection(db, args.sources, args.start, args.end)
            return result, int(any(value["status"] != "ok" for value in result.values()))
        if command == "import":
            return import_rows(db, args.file, args.covered), 0
        if command == "status":
            rows = documents(db)
            return {"documents": Counter(row.source for row in rows), "collections": coverage_rows(db)}, 0
        if command == "daily":
            today = utc_now().date()
            who_start = today - timedelta(days=90) if coverage(db).get("who") else date(1996, 1, 1)
            health = run_collection(db, ["who"], who_start, today)
            for source in args.signals:
                span = 1 if source == "gdelt" else 21
                health.update(run_collection(db, [source], today - timedelta(days=span), today))
            db.commit()
            if health["who"]["status"] != "ok" or not any(health[source]["status"] == "ok" for source in args.signals):
                return {"source_health": health, "error": "WHO or all configured signal refreshes failed"}, 1
            return live_command(db, args, health), 0
        if command == "watchlist":
            health = {row["source"]: {"status": row["status"], "records": row["count"]}
                      for row in coverage_rows(db) if row["end"] == str(utc_now().date())}
            return live_command(db, args, health), 0
        rows = documents(db)
        intervals = coverage(db)
        if command == "score":
            result = score_watchlist(args.output, reports(rows), intervals)
            return {"commitments": len(result["days"]), "mature": sum(day["mature"] for day in result["days"])}, 0
        if command == "review-sample":
            if args.size < 1:
                raise ValueError("Review sample size must be positive")
            return sample_for_review(rows, args.output, args.size, include_labels=args.include_labels), 0
        if command == "review-score":
            return score_review(rows, args.file), 0
        snapshots = list(build_snapshots(rows, args.start, args.end, intervals, indicator_rows(db)))
        if command == "export":
            return export_dataset(args.output, snapshots, args.start, args.end, intervals), 0
        if command == "backtest":
            regions = dict(db.execute("SELECT country,region FROM regions"))
            output = backtest(snapshots, args.start, args.end, args.test_year, intervals, reports(rows), args.model,
                              regions)
            write_atomic(args.output, canonical_json(output))
            return {"file": str(args.output), "folds": sorted(output), "snapshots": len(snapshots)}, 0
        if command == "train":
            from io import BytesIO

            import joblib

            eligible = [row for row in snapshots if date.fromisoformat(row["day"]) + HORIZON <= args.end]
            model = fit(args.model, eligible)
            model["trained_as_of"] = args.end.isoformat()
            stream = BytesIO()
            joblib.dump(model, stream)
            write_atomic(args.output, stream.getvalue())
            return {"file": str(args.output), "training_rows": model["training_rows"],
                    "training_positives": model["training_positives"]}, 0
    raise AssertionError("unreachable")


def main(argv=None):
    args = settings().parse_args(argv)
    try:
        result, status = execute(args)
    except (ImportError, OSError, ValueError, KeyError, sqlite3.Error) as error:
        print(f"outbreak: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return status
