"""Temporal model comparison and report-level lead-time evaluation."""

import math
import random
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean, median

from .pipeline import DAY, HORIZON, covered

MODELS = ("heuristic", "logistic", "lightgbm", "lightgbm_ecdc")


def heuristic(row):
    features = row["features"]
    return features["priority"] * (
        max(0, features["document_growth"]) + math.log1p(features["documents_7d"])
        + 0.5 * features["official_source_count"] + 0.2 * features["source_count"]
    )


def vector(row, fields):
    return [float("nan") if row["features"].get(name) is None else row["features"][name] for name in fields]


def examples(rows, label):
    eligible = [row for row in rows if row[label]["value"] is not None]
    return eligible, [row[label]["value"] for row in eligible]


def fit(model_name, rows):
    if model_name == "heuristic":
        return {"name": "heuristic"}
    train, labels = examples(rows, "who")
    if len(set(labels)) < 2:
        raise ValueError("WHO training data requires at least one positive and one negative snapshot")
    fields = sorted(train[0]["features"])
    features = [vector(row, fields) for row in train]
    if model_name == "logistic":
        from sklearn.impute import SimpleImputer
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler

        model = make_pipeline(SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
                              StandardScaler(), LogisticRegression(max_iter=1000, random_state=42))
        model.fit(features, labels)
    else:
        import lightgbm as lgb
        import numpy as np

        parameters = {"objective": "binary", "verbosity": -1, "seed": 42, "deterministic": True,
                      "force_col_wise": True, "num_threads": 1, "min_data_in_leaf": 5,
                      "feature_pre_filter": False, "num_leaves": 15, "learning_rate": 0.05}
        initial = None
        if model_name == "lightgbm_ecdc":
            secondary, secondary_labels = examples(rows, "ecdc")
            if len(set(secondary_labels)) < 2:
                raise ValueError("ECDC pretraining requires at least one positive and one negative snapshot")
            dataset = lgb.Dataset(np.asarray([vector(row, fields) for row in secondary]), label=secondary_labels,
                                  feature_name=fields)
            initial = lgb.train(parameters, dataset, num_boost_round=25)
        dataset = lgb.Dataset(np.asarray(features), label=labels, feature_name=fields)
        model = lgb.train(parameters, dataset, init_model=initial, num_boost_round=50)
    return {"name": model_name, "fields": fields, "estimator": model,
            "training_rows": len(train), "training_positives": sum(labels)}


def scores(model, rows):
    if model["name"] == "heuristic":
        return [heuristic(row) for row in rows]
    if not rows:
        return []
    inputs = [vector(row, model["fields"]) for row in rows]
    estimator = model["estimator"]
    if model["name"] == "logistic":
        predictions = estimator.predict_proba(inputs)[:, 1]
    else:
        predictions = estimator.predict(inputs)
    return [float(score) for score in predictions]


def by_score(pair):
    row, score = pair
    return -score, row["day"], row["event_id"]


def monday(day):
    return day - timedelta(days=day.weekday())


def average_precision(ranked):
    positives = sum(row["who"]["value"] for row, _ in ranked)
    if not positives:
        return None
    true_positives = previous_true_positives = 0
    ap = 0.0
    for index, (row, score) in enumerate(ranked):
        true_positives += row["who"]["value"]
        if index == len(ranked) - 1 or ranked[index + 1][1] != score:
            ap += (true_positives - previous_true_positives) / positives * true_positives / (index + 1)
            previous_true_positives = true_positives
    return ap


def summary(values, statistic):
    if not values:
        return {"estimate": None, "ci95": None, "n": 0}
    interval = None
    if len(values) >= 2:
        rng = random.Random(42)
        estimates = sorted(statistic(rng.choices(values, k=len(values))) for _ in range(1000))
        interval = [round(estimates[24], 4), round(estimates[974], 4)]
    return {"estimate": round(statistic(values), 4), "ci95": interval, "n": len(values)}


def evaluate(rows, predictions, eligible_days, new_reports, regions=None):
    ranked = sorted(zip(rows, predictions, strict=True), key=by_score)
    daily = defaultdict(list)
    weekly_candidates = defaultdict(dict)
    week_days = defaultdict(list)
    for day in eligible_days:
        week_days[monday(day)].append(day)
    for row, score in ranked:
        day = date.fromisoformat(row["day"])
        daily[day].append((row, score))
        weekly_candidates[monday(day)].setdefault(row["event_id"], (row, score))
    weekly = []
    for week, dates in sorted(week_days.items()):
        top = sorted(weekly_candidates[week].values(), key=by_score)[:10]
        expected = {report.id for report in new_reports if any(day < report.date <= day + HORIZON for day in dates)}
        hits = {row["who"]["report_id"] for row, _ in top if row["who"]["value"] == 1}
        weekly.append({"week": week.isoformat(), "snapshot_days": len(dates), "alerts": len(top),
                       "matching_alerts": sum(row["who"]["value"] for row, _ in top),
                       "eligible_reports": len(expected), "caught_reports": len(hits & expected)})
    detections = {}
    first_alerts = {}
    unmatched = []
    for day, pairs in sorted(daily.items()):
        for rank, (row, score) in enumerate(pairs[:10], start=1):
            first_alerts.setdefault(row["event_id"], (day, rank))
            label = row["who"]
            if label["value"] == 0:
                unmatched.append({"day": row["day"], "event_id": row["event_id"], "rank": rank,
                                  "disease": row["disease"], "country": row["country"],
                                  "score": round(score, 6), "evidence": row["evidence"]})
                continue
            first_day, first_rank = first_alerts[row["event_id"]]
            previous = detections.get(label["report_id"])
            if previous is None or first_day.isoformat() < previous["first_alert"]:
                detections[label["report_id"]] = {
                    "report_id": label["report_id"], "report_url": label["url"], "published": label["published"],
                    "first_alert": str(first_day), "first_horizon_hit": row["day"],
                    "lead_days": (date.fromisoformat(label["published"]) - first_day).days,
                    "event_id": row["event_id"], "disease": row["disease"], "country": row["country"],
                    "region": (regions or {}).get(row["country"], "Unclassified"), "rank": first_rank,
                }
    breakdown = {}
    for field in ("region", "disease", "country"):
        groups = defaultdict(list)
        for item in detections.values():
            groups[item[field]].append(item["lead_days"])
        breakdown[field] = {group: summary(values, median) for group, values in sorted(groups.items())}
    return {
        "snapshots": len(rows), "positive_snapshots": sum(row["who"]["value"] for row in rows),
        "average_precision": average_precision(ranked),
        "weekly_precision_at_10": summary([week["matching_alerts"] / week["alerts"] for week in weekly
                                           if week["alerts"]], mean),
        "weekly_recall_at_10": summary([week["caught_reports"] / week["eligible_reports"] for week in weekly
                                        if week["eligible_reports"]], mean),
        "median_lead_days": summary([item["lead_days"] for item in detections.values()], median),
        "lead_breakdown": breakdown, "detections": list(detections.values()), "weeks": weekly,
        "unmatched_top_10": unmatched,
    }


def backtest(rows, start, end, test_years, intervals, report_index, model_names=MODELS, regions=None):
    results = {}
    who_intervals = intervals.get("who", ())
    signal_intervals = sorted(interval for source, periods in intervals.items()
                              if source in {"gdelt", "reliefweb", "idsp", "africa_cdc", "cdc_han"}
                              for interval in periods)
    new_reports = [item for key, items in report_index.items() if key[0] == "who" for item in items if item.new]
    for year in test_years:
        cutoff = date(year, 1, 1)
        train = [row for row in rows if date.fromisoformat(row["day"]) + HORIZON < cutoff]
        first_day, last_day = max(start, cutoff), min(end, date(year, 12, 31))
        eligible_days = {first_day + offset * DAY for offset in range((last_day - first_day).days + 1)
                         if covered(who_intervals, first_day + (offset + 1) * DAY,
                                    first_day + offset * DAY + HORIZON)
                         and covered(signal_intervals, first_day + offset * DAY, first_day + offset * DAY)}
        test = [row for row in rows if date.fromisoformat(row["day"]) in eligible_days
                and row["who"]["value"] is not None]
        fold = {"test_days": len(eligible_days), "training_cutoff": str(cutoff - HORIZON - DAY), "models": {}}
        for name in model_names:
            try:
                model = fit(name, train)
            except ValueError as error:
                fold["models"][name] = {"status": "insufficient_labels", "reason": str(error)}
                continue
            fold["models"][name] = evaluate(test, scores(model, test), eligible_days, new_reports, regions)
        results[year] = fold
    return results
