"""Bounded collectors for public outbreak metadata and label sources."""

import hashlib
import os
import re
import time
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .extract import LEXICON, diseases
from .store import Document, record_collection, store_documents, utc_now

WHO = "https://www.who.int/api/news/diseaseoutbreaknews"
GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
RELIEFWEB = "https://api.reliefweb.int/v2/reports"
HAN = "https://www.cdc.gov/han/php/modules/han-archive.static.json"
WORLD_BANK = "https://api.worldbank.org/v2/country/all/indicator/"
INDICATORS = ("SH.MED.PHYS.ZS", "SH.XPD.CHEX.GD.ZS")
DAY = timedelta(days=1)


class SourceError(RuntimeError):
    pass


class SourceDisabled(SourceError):
    pass


def retry_delay(header, fallback):
    if not header:
        return fallback
    if header.isdecimal():
        return max(1, int(header))
    try:
        return max(1, (parsedate_to_datetime(header) - utc_now()).total_seconds())
    except (TypeError, ValueError):
        return fallback


def get(client, url, **kwargs):
    for attempt in range(3):
        try:
            response = client.get(url, **kwargs)
            if response.status_code == 429 or response.status_code >= 500:
                wait = retry_delay(response.headers.get("Retry-After"), 2 ** (attempt + 1))
                if attempt < 2 and wait <= 30:
                    time.sleep(wait)
                    continue
            response.raise_for_status()
            return response
        except httpx.TransportError:
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))
    raise AssertionError("unreachable")


def json_data(response):
    try:
        return response.json()
    except ValueError as error:
        raise SourceError(f"Expected JSON from {response.url.host}") from error


def clean(text: str | None) -> str:
    return " ".join(BeautifulSoup(text, "html.parser").get_text(" ").split()) if text else ""


def make_document(response, source, native_id, published, url, title, *, archive=True, **metadata):
    fetched = utc_now()
    request_url = str(response.url)
    if source == "reliefweb":
        request_url = str(response.url.copy_remove_param("appname"))
    return Document(source, str(native_id), published, published if archive else max(published, fetched.date()),
                    url, title, fetched_at=fetched.isoformat(), source_url=request_url,
                    raw_sha256=hashlib.sha256(response.content).hexdigest(), **metadata)


def who(client, start, end):
    fields = "Id,Title,PublicationDate,ItemDefaultUrl,UrlName,Summary"
    clause = f"PublicationDate ge {start}T00:00:00Z and PublicationDate lt {end + DAY}T00:00:00Z"
    offset = 0
    seen = set()
    while True:
        query = urlencode({"$filter": clause, "$orderby": "PublicationDate asc,Id asc",
                           "$select": fields, "$top": 100, "$skip": offset}, safe="$,:-", quote_via=quote)
        response = get(client, f"{WHO}?{query}")
        data = json_data(response)
        rows = data.get("value")
        if not isinstance(rows, list):
            raise SourceError("WHO response lacks an OData value array")
        if not rows:
            return
        for row in rows:
            native_id = row["Id"]
            if native_id in seen:
                raise SourceError("WHO pagination returned a duplicate report ID")
            seen.add(native_id)
            published = date.fromisoformat(row["PublicationDate"][:10])
            if not start <= published <= end:
                raise SourceError("WHO returned a report outside the requested dates")
            slug = (row.get("ItemDefaultUrl") or row["UrlName"]).strip("/")
            yield make_document(response, "who", native_id, published,
                                f"https://www.who.int/emergencies/disease-outbreak-news/item/{slug}",
                                clean(row["Title"]), snippet=clean(row.get("Summary"))[:420],
                                publisher="WHO", language="en")
        offset += len(rows)


def days(start, end):
    for offset in range((end - start).days + 1):
        yield start + offset * DAY


def gdelt(client, start, end):
    if start < utc_now().date() - timedelta(days=89):
        raise SourceDisabled("GDELT DOC only supplies a rolling recent window; import older matched metadata")
    terms = [aliases.split("|")[0] for _, aliases in LEXICON.values()]
    last_request = None
    for day in days(start, end):
        for offset in range(0, len(terms), 11):
            if last_request is not None:
                time.sleep(max(0, 5.2 - (time.monotonic() - last_request)))
            last_request = time.monotonic()
            query = "(" + " OR ".join(f'"{term}"' for term in terms[offset:offset + 11]) + ")"
            response = get(client, GDELT, params={"query": query, "mode": "artlist", "format": "json",
                                                   "sort": "datedesc", "maxrecords": 250,
                                                   "startdatetime": day.strftime("%Y%m%d000000"),
                                                   "enddatetime": day.strftime("%Y%m%d235959")})
            if not response.content.strip():
                raise SourceError("GDELT returned an empty response body")
            rows = json_data(response).get("articles")
            if not isinstance(rows, list):
                raise SourceError("GDELT response lacks an articles array")
            for row in rows:
                title = clean(row.get("title"))
                if not title or not diseases(title) or not row.get("url"):
                    continue
                observed = datetime.strptime(row["seendate"], "%Y%m%dT%H%M%SZ").date()
                if start <= observed <= end:
                    yield make_document(response, "gdelt", row["url"], observed, row["url"], title,
                                        publisher=row.get("domain", ""), language=row.get("language", "und"))
            if len(rows) >= 250:
                raise SourceError(f"GDELT result cap reached on {day}; source coverage is partial")


def reliefweb(client, start, end):
    appname = os.getenv("RELIEFWEB_APPNAME")
    if not appname:
        raise SourceDisabled("RELIEFWEB_APPNAME must hold an approved app name")
    # Search terms are quoted and evaluated by ReliefWeb's documented search syntax.
    terms = " OR ".join(f'"{aliases.split("|")[0]}"' for _, aliases in LEXICON.values())
    offset = 0
    fields = ["title", "url", "date", "primary_country", "source", "language", "headline.summary"]
    while True:
        params = [("appname", appname), ("limit", 250), ("offset", offset), ("sort[]", "date.created:asc"),
                  ("preset", "analysis"), ("query[value]", terms), ("filter[field]", "date.created"),
                  ("filter[value][from]", f"{start}T00:00:00Z"), ("filter[value][to]", f"{end}T23:59:59Z")]
        params += [("fields[include][]", name) for name in fields]
        response = get(client, RELIEFWEB, params=params)
        data = json_data(response)
        rows = data.get("data")
        if not isinstance(rows, list) or not isinstance(data.get("totalCount"), int):
            raise SourceError("ReliefWeb response lacks data or totalCount")
        for row in rows:
            source = row["fields"]
            created = date.fromisoformat(source["date"]["created"][:10])
            title = clean(source.get("title"))
            snippet = clean(source.get("headline", {}).get("summary"))[:420]
            if not title or not diseases(f"{title} {snippet}"):
                continue
            publishers = source.get("source") or [{}]
            languages = source.get("language") or [{}]
            country = source.get("primary_country") or {}
            yield make_document(response, "reliefweb", row["id"], created, source["url"], title,
                                snippet=snippet, country=country.get("iso3", country.get("name", "")),
                                publisher=publishers[0].get("name", "ReliefWeb"),
                                language=languages[0].get("code", "und"))
        offset += len(rows)
        if offset >= data["totalCount"]:
            return
        if not rows:
            raise SourceError("ReliefWeb pagination ended before totalCount")


def cdc_han(client, start, end):
    response = get(client, HAN)
    archive = json_data(response)["response"]
    rows = archive["docs"]
    if not rows:
        raise SourceError("CDC HAN archive has no records")
    highest = 0
    for row in rows:
        notice = re.search(r"han(\d+)\.html$", row["permalink"], re.IGNORECASE)
        if not notice:
            continue
        highest = max(highest, int(notice[1]))
        published = date.fromisoformat(row["cdc_last_reviewed_date_dt"][:10])
        title = clean(row["title_txt"])
        snippet = clean(row.get("excerpt_txt"))[:420]
        if start <= published <= end and diseases(f"{title} {snippet}"):
            yield make_document(response, "cdc_han", notice[1], published, row["permalink"], title,
                                snippet=snippet, publisher="US CDC", language="en")
    # CDC's static archive cache may end before the live archive. Public notice
    # pages have consecutive IDs. Bound discovery and stop after three misses.
    missed = 0
    for number in range(highest + 1, highest + 76):
        native_id = f"{number:05d}"
        url = f"https://www.cdc.gov/han/php/notices/han{native_id}.html"
        try:
            detail = get(client, url)
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
            missed += 1
            if missed == 3:
                break
            continue
        missed = 0
        page = BeautifulSoup(detail.content, "html.parser")
        stamp = page.select_one('meta[property="cdc:first_published"]')
        heading = page.select_one("main h1") or page.select_one("h1")
        displayed = page.select_one("main time") or page.select_one("time")
        stamp_text = (stamp.get("content") or "") if stamp else ""
        if not stamp_text and displayed:
            stamp_text = displayed.get_text(" ", strip=True).removeprefix("Updated ")
            stamp_text = stamp_text.replace("Sept.", "Sep.")
        if not stamp_text or not heading:
            raise SourceError(f"CDC HAN notice {native_id} lacks a date or title")
        format_ = "%b. %d, %Y" if "." in stamp_text else "%B %d, %Y"
        published = datetime.strptime(stamp_text, format_).date()
        title = heading.get_text(" ", strip=True)
        summary = page.select_one('meta[name="description"]')
        snippet = clean(summary.get("content"))[:420] if summary else ""
        if start <= published <= end and diseases(f"{title} {snippet}"):
            yield make_document(detail, "cdc_han", native_id, published, str(detail.url), title,
                                snippet=snippet, publisher="US CDC", language="en")
    else:
        raise SourceError("CDC HAN notice discovery reached the request cap")


def world_bank(client, db, start, end):
    fetched = utc_now().date().isoformat()
    count = 0
    region_response = get(client, "https://api.worldbank.org/v2/country",
                          params={"format": "json", "per_page": 400})
    _, countries = json_data(region_response)
    db.executemany("INSERT OR REPLACE INTO regions VALUES (?, ?)",
                   [(row["id"], row["region"]["value"]) for row in countries
                    if row["region"]["value"] != "Aggregates"])
    for indicator in INDICATORS:
        page = 1
        while True:
            response = get(client, WORLD_BANK + indicator, params={"date": f"{start.year}:{end.year}",
                                                                   "format": "json", "per_page": 1000,
                                                                   "page": page})
            meta, rows = json_data(response)
            entries = [(row["countryiso3code"], int(row["date"]), indicator, fetched,
                        float(row["value"]), str(response.url)) for row in rows or ()
                       if row["countryiso3code"] and row["value"] is not None]
            db.executemany("INSERT OR IGNORE INTO indicators VALUES (?, ?, ?, ?, ?, ?)", entries)
            count += len(entries)
            page += 1
            if page > int(meta["pages"]):
                break
    return count


def run_collection(db, sources, start, end):
    from .official import africa_cdc, ecdc, idsp

    collectors = {"who": who, "gdelt": gdelt, "reliefweb": reliefweb, "cdc_han": cdc_han,
                  "ecdc": ecdc, "idsp": idsp, "africa_cdc": africa_cdc}
    results = {}
    headers = {"User-Agent": os.getenv("OUTBREAK_USER_AGENT", "OutbreakReportEarlyWarning/0.1 (research)")}
    with httpx.Client(headers=headers, follow_redirects=True, timeout=httpx.Timeout(25, connect=10)) as client:
        for source in sources:
            count = 0
            status, detail = "ok", ""
            try:
                if source == "world_bank":
                    count = world_bank(client, db, start, end)
                else:
                    for document in collectors[source](client, start, end):
                        store_documents(db, (document,))
                        count += 1
            except (SourceError, httpx.HTTPError, KeyError, TypeError, ValueError) as error:
                status = "skipped" if isinstance(error, SourceDisabled) else "error"
                # Strip upstream query strings and never print the ReliefWeb app name.
                detail = (f"HTTP {error.response.status_code} ({error.request.url.host})"
                          if isinstance(error, httpx.HTTPStatusError) else str(error))
                secret = os.getenv("RELIEFWEB_APPNAME")
                if secret:
                    detail = detail.replace(secret, "[redacted]")
            record_collection(db, source, start, end, status, count, detail)
            results[source] = {"status": status, "records": count, "detail": detail}
    return results


def valid_source_url(url, host):
    target = urlsplit(url)
    return target.scheme == "https" and target.hostname in {host, f"www.{host}"}


def same_site(page_url, href):
    target = urljoin(page_url, href)
    return target if valid_source_url(target, urlsplit(page_url).hostname.removeprefix("www.")) else None
