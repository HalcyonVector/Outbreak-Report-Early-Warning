import json
from datetime import UTC, date, datetime

import pytest

from outbreak.benchmark import evaluate, fit, scores
from outbreak.extract import extract
from outbreak.pipeline import build_snapshots, reports
from outbreak.publish import commit_watchlist, read_log, score_watchlist
from outbreak.store import Document, coverage, database, record_collection, store_documents


def day(value):
    return date.fromisoformat(value)


def document(source, id_, available, title, *, released=None, **kwargs):
    return Document(source, id_, day(released or available), day(available), f"https://example.org/{id_}",
                    title, **kwargs)


def test_asof_deduplication_and_update_exclusion():
    signal = document("gdelt", "a", "2025-01-01", "First cholera outbreak in Kenya", publisher="News")
    duplicate = document("gdelt", "a?utm_source=newsletter", "2025-01-02", signal.title, publisher="Wire")
    late = document("gdelt", "b", "2025-01-06", "Kenya cholera outbreak reached 102 cases", released="2025-01-01")
    notice = document("who", "n", "2025-01-08", "Cholera — Kenya")
    update = document("who", "u", "2025-01-22", "Cholera — Kenya — update 2")
    interval = {"who": [(day("2024-12-01"), day("2025-02-28"))]}
    data = [signal, duplicate, late, notice, update]
    assert [item.new for item in reports(data)["who", "cholera", "KEN"]] == [True, False]
    rows = list(build_snapshots(data, day("2025-01-02"), day("2025-01-10"), interval))
    assert [row["day"] for row in rows] == [f"2025-01-0{i}" for i in range(2, 8)]
    assert rows[0]["features"]["documents_7d"] == 1
    assert rows[0]["features"]["cases"] is None
    assert rows[-1]["features"]["cases"] == 102
    assert rows[0]["who"]["report_id"] == "who:n"
    assert rows[0]["ecdc"] == {"value": None}
    assert next(build_snapshots(data, day("2025-01-03"), day("2025-01-03"), {}))["who"] == {"value": None}


def test_multilingual_extraction_and_distinct_states():
    multilingual = document("gdelt", "a", "2025-01-02", "भारत में हैजा का प्रकोप")
    assert [(m.disease, m.country) for m in extract(multilingual)] == [("cholera", "IND")]
    data = [document("idsp", state, "2025-01-01", "Nipah", country="IND", admin1=state)
            for state in ("Kerala", "West Bengal")]
    rows = list(build_snapshots(data, day("2025-01-01"), day("2025-01-01"), {}))
    assert {row["admin1"] for row in rows} == {"Kerala", "West Bengal"}
    assert len({row["event_id"] for row in rows}) == 2


def test_append_only_documents_and_full_day_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr("outbreak.store.utc_now", lambda: datetime(2025, 1, 2, 14, tzinfo=UTC))
    with database(tmp_path / "data.sqlite") as db:
        row = document("who", "a", "2025-01-01", "Cholera — Kenya")
        assert store_documents(db, [row, row]) == 1
        record_collection(db, "who", day("2025-01-01"), day("2025-01-02"), "ok", 1)
        record_collection(db, "ecdc", day("2025-01-01"), day("2025-01-02"), "error", 1)
        assert coverage(db) == {"who": [(day("2025-01-01"), day("2025-01-01"))]}
        assert coverage(db, closed_labels=False)["who"][0][1] == day("2025-01-02")


def test_lead_time_starts_at_first_alert_even_before_the_target_window():
    signal = document("gdelt", "a", "2025-01-01", "Cholera outbreak in Kenya")
    notice = document("who", "n", "2025-01-19", "Cholera — Kenya")
    data = [signal, notice]
    intervals = {"who": [(day("2025-01-01"), day("2025-02-01"))]}
    rows = list(build_snapshots(data, day("2025-01-01"), day("2025-01-05"), intervals))
    report = reports(data)["who", "cholera", "KEN"]
    results = evaluate(rows, [1.0] * len(rows), {day(row["day"]) for row in rows}, report)
    assert results["detections"][0]["first_horizon_hit"] == "2025-01-05"
    assert results["median_lead_days"]["estimate"] == 18


@pytest.mark.parametrize("name", ["logistic", "lightgbm", "lightgbm_ecdc"])
def test_models_train_on_two_targets(name):
    rows = [{"features": {"a": index, "b": None if index % 3 else 2}, "who": {"value": int(index >= 16)},
             "ecdc": {"value": int(index % 4 == 0)}} for index in range(30)]
    result = scores(fit(name, rows), rows)
    assert len(result) == len(rows)
    assert all(0 <= probability <= 1 for probability in result)


def test_prediction_chain_idempotence_maturity_and_tampering(tmp_path, monkeypatch):
    def frozen(value):
        return datetime.fromisoformat(value).replace(tzinfo=UTC)

    monkeypatch.setattr("outbreak.publish.utc_now", lambda: frozen("2025-01-01T10:00:00"))
    signal = document("gdelt", "a", "2025-01-01", "Cholera outbreak in Kenya")
    row = next(build_snapshots([signal], day("2025-01-01"), day("2025-01-01"), {}, with_labels=False))
    first = commit_watchlist(tmp_path, [row], {"name": "heuristic"}, {})
    original = first.read_bytes()
    assert commit_watchlist(tmp_path, [], {"name": "heuristic"}, {}) == first
    assert first.read_bytes() == original
    monkeypatch.setattr("outbreak.publish.utc_now", lambda: frozen("2025-01-16T12:00:00"))
    commit_watchlist(tmp_path, [], {"name": "heuristic"}, {})
    assert len(list(read_log(tmp_path))) == 2
    dates = {"who": [(day("2025-01-02"), day("2025-01-15"))]}
    notice = document("who", "n", "2025-01-15", "Cholera — Kenya")
    assert score_watchlist(tmp_path, reports([notice]), dates)["days"][0]["precision_at_10"] == 1
    index = json.loads((tmp_path / "index.json").read_bytes())
    assert index["predictions"] == 2 and index["mature_predictions"] == 1
    assert index["latest_commitment"] == "predictions/2025-01-16.json"
    assert index["head_sha256"] == json.loads((tmp_path / "latest.json").read_bytes())["sha256"]
    entry = json.loads(original)
    entry["prediction"]["model"] = "edited"
    first.write_text(json.dumps(entry), encoding="utf-8")
    with pytest.raises(ValueError, match="commitment chain"):
        list(read_log(tmp_path))
