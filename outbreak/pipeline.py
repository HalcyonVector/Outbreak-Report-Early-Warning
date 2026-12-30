"""Point-in-time association, deduplication, snapshots and target construction."""

import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit

from .collect import INDICATORS, days
from .extract import LEXICON, Mention, extract, normalize
from .store import LABELS, Document

DAY = timedelta(days=1)
HORIZON = 14 * DAY
EVENT_GAP = 21 * DAY
WHO_GAP = 60 * DAY
OFFICIAL = frozenset({"reliefweb", "idsp", "africa_cdc", "cdc_han"})
TRACKING_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref"}


def canonical_url(url):
    parts = urlsplit(url)
    query = urlencode(sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                             if not key.lower().startswith("utm_") and key.lower() not in TRACKING_KEYS))
    return (parts.netloc.casefold().removeprefix("www."), parts.path.rstrip("/"), query)


@lru_cache(maxsize=8192)
def text_vector(title):
    words = " ".join(re.findall(r"[^\W_]+", normalize(title)))
    grams = Counter(words[index:index + 3] for index in range(max(0, len(words) - 2)))
    magnitude = math.sqrt(sum(value * value for value in grams.values())) or 1
    return {gram: count / magnitude for gram, count in grams.items()}


def similarity(left, right):
    a, b = text_vector(left), text_vector(right)
    return sum(value * b.get(gram, 0) for gram, value in a.items())


def compatible(left: str, right: str) -> bool:
    return not left or not right or left.casefold() == right.casefold()


@dataclass
class Event:
    id: str
    disease: str
    country: str
    admin1: str
    first: date
    last: date
    evidence: list[tuple[Document, Mention]] = field(default_factory=list)

    def add(self, document, mention):
        self.admin1 = self.admin1 or mention.admin1
        self.last = document.available
        self.evidence.append((document, mention))

    def distinct(self, start, end):
        kept = []
        for document, mention in self.evidence:
            if not start <= document.available <= end:
                continue
            # Syndication can cross publishers. Official table rows can share a PDF or title.
            if document.source in {"gdelt", "reliefweb"} and any(
                prior.source in {"gdelt", "reliefweb"} and (
                    canonical_url(document.url) == canonical_url(prior.url)
                    or (document.available - prior.available <= 3 * DAY
                        and similarity(document.title, prior.title) >= 0.91)
                ) for prior, _ in kept
            ):
                continue
            kept.append((document, mention))
        return kept


def add_signal(active, document, mention):
    key = (mention.disease, mention.country)
    options = [event for event in active[key] if compatible(event.admin1, mention.admin1)]
    # Place-specific events remain separate, even when their titles are very similar.
    if options:
        def association(event):
            similarity_to_event = max(similarity(document.title, item.title) for item, _ in event.evidence[-5:])
            exact_area = bool(mention.admin1 and event.admin1 == mention.admin1)
            return exact_area, similarity_to_event, event.last, event.id

        if not mention.admin1 and len({event.admin1 for event in options if event.admin1}) > 1:
            nearby = [event for event in options if not event.admin1 or association(event)[1] >= 0.55]
            options = nearby
        if options:
            best = max(options, key=association)
            best.add(document, mention)
            return
    event_id = hashlib.sha256(f"{mention.disease}|{mention.country}|{document.id}".encode()).hexdigest()[:24]
    event = Event(event_id, mention.disease, mention.country, mention.admin1, document.available, document.available)
    event.add(document, mention)
    active[key].append(event)


@dataclass(frozen=True)
class Report:
    id: str
    disease: str
    country: str
    admin1: str
    date: date
    available: date
    url: str
    new: bool


def reports(source_documents):
    history = defaultdict(list)
    output = defaultdict(list)
    for document in sorted(source_documents, key=lambda row: (row.published, row.id)):
        if document.source not in LABELS:
            continue
        for mention in extract(document):
            key = (document.source, mention.disease, mention.country)
            prior = history[key]
            continuation = any(compatible(report.admin1, mention.admin1)
                               and document.published - report.date <= WHO_GAP for report in reversed(prior))
            report = Report(document.id, mention.disease, mention.country, mention.admin1, document.published,
                            document.available, document.url,
                            document.source != "who" or not (mention.update or continuation))
            prior.append(report)
            output[key].append(report)
    return output


def covered(intervals, start, end):
    next_day = start
    for lower, upper in intervals:
        if lower > next_day:
            break
        if upper >= next_day:
            next_day = upper + DAY
        if next_day > end:
            return True
    return False


def climate_frequency(history, day):
    recent = [stamp for stamp in history if day - 365 * DAY <= stamp < day]
    days_with_same_month = sum(stamp.month in {day.month, (day.month - 2) % 12 + 1, day.month % 12 + 1}
                               for stamp in recent)
    return 1 / (1 + days_with_same_month)


def indicators_asof(indicators, country, day):
    values = {name: None for name in INDICATORS}
    candidates = [row for row in indicators.get(country, ()) if row[2] <= day and row[0] <= day.year - 2]
    for year, name, vintage, value in sorted(candidates):
        values[name] = value
    return values


def features(event, day, who_history, signal_history, indicators):
    seen = event.distinct(day - 13 * DAY, day)
    current = [(doc, mention) for doc, mention in seen if doc.available >= day - 6 * DAY]
    previous = [(doc, mention) for doc, mention in seen if doc.available < day - 6 * DAY]
    current_cases = max((item.cases for _, item in current if item.cases is not None), default=None)
    current_deaths = max((item.deaths for _, item in current if item.deaths is not None), default=None)
    prior_cases = max((item.cases for _, item in previous if item.cases is not None), default=None)
    prior_deaths = max((item.deaths for _, item in previous if item.deaths is not None), default=None)
    count = len(current)
    previous_count = len(previous)
    publisher_names = {doc.publisher.casefold() or doc.source for doc, _ in current}
    languages = {doc.language.casefold() for doc, _ in current if doc.language != "und"}
    official_sources = {doc.source for doc, _ in current} & OFFICIAL
    return {
        "documents_7d": count, "documents_previous_7d": previous_count,
        "document_growth": (count - previous_count) / max(previous_count, 1),
        "source_count": len(publisher_names), "language_count": len(languages),
        "official_source_count": len(official_sources),
        "priority": LEXICON[event.disease][0], "cases": current_cases, "deaths": current_deaths,
        "case_growth": current_cases - prior_cases if current_cases is not None and prior_cases is not None else None,
        "death_growth": current_deaths - prior_deaths if current_deaths is not None and prior_deaths is not None else None,
        "unusual_cue": int(any(item.unusual for _, item in current)),
        "seasonal_rarity": climate_frequency(signal_history, day),
        "past_who_reports_365d": len({report.id for report in who_history if report.new
                                     and day - 365 * DAY <= report.date <= day and report.available <= day}),
        "event_age_days": (day - event.first).days,
        **indicators_asof(indicators, event.country, day),
    }


def target_for(day, horizon_reports, admin1, intervals):
    if not covered(intervals, day + DAY, day + HORIZON):
        return {"value": None}
    report = next((item for item in horizon_reports if item.new and day < item.date <= day + HORIZON
                   and compatible(admin1, item.admin1)), None)
    if report:
        return {"value": 1, "report_id": report.id, "published": report.date.isoformat(), "url": report.url}
    return {"value": 0}


def build_snapshots(source_documents, start, end, intervals, indicators=None, *, with_labels=True):
    label_index = reports(source_documents)
    country_history = defaultdict(list)
    for (source, _, country), report_rows in label_index.items():
        if source == "who":
            country_history[country].extend(report_rows)
    signals = defaultdict(list)
    for document in source_documents:
        if document.source not in LABELS and document.available <= end:
            signals[document.available].append(document)
    first = min(start, min(signals, default=start))
    active = defaultdict(list)
    historical = defaultdict(list)
    for day in days(first, end):
        for key in list(active):
            active[key] = [event for event in active[key] if day - event.last <= EVENT_GAP]
            if not active[key]:
                del active[key]
        for document in sorted(signals[day], key=lambda row: row.id):
            for mention in extract(document):
                add_signal(active, document, mention)
                key = (mention.disease, mention.country)
                if not historical[key] or historical[key][-1] != day:
                    historical[key].append(day)
        if day < start:
            continue
        for (disease, country), events in active.items():
            who_history = label_index.get(("who", disease, country), ())
            ecdc_history = label_index.get(("ecdc", disease, country), ())
            for event in events:
                if any(event.first - WHO_GAP <= report.date <= day and report.available <= day
                       and compatible(event.admin1, report.admin1) for report in who_history):
                    continue
                latest = event.distinct(day - EVENT_GAP, day)[-3:]
                row = {"event_id": event.id, "day": day.isoformat(), "disease": disease, "country": country,
                       "admin1": event.admin1, "first_seen": event.first.isoformat(),
                       "evidence": [{"id": doc.id, "source": doc.source, "url": doc.url,
                                     "available": doc.available.isoformat()} for doc, _ in latest],
                       "features": features(event, day, country_history[country], historical[disease, country],
                                            indicators or {})}
                if with_labels:
                    row["who"] = target_for(day, who_history, event.admin1, intervals.get("who", ()))
                    row["ecdc"] = target_for(day, ecdc_history, event.admin1, intervals.get("ecdc", ()))
                yield row
