"""Official PDF and bulletin adapters. Retain event metadata only."""

import io
import re
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pdfplumber
from bs4 import BeautifulSoup
from pdfminer.pdfexceptions import PDFException
from pdfminer.psparser import PSException

from .collect import SourceError, get, make_document, same_site
from .extract import admin_area, diseases

ECDC_DAILY = "https://www.ecdc.europa.eu/en/public-health-events"
ECDC_WEEKLY = "https://www.ecdc.europa.eu/en/publications-and-data/monitoring/weekly-threats-reports"
ECDC_TRANSITION = date(2026, 10, 17)
IDSP = "https://ncdc.mohfw.gov.in/includes/WeeklyOutbreaks.php"
AFRICA_CDC = ("https://africacdc.org/thematic-area/surveillance-and-disease-intelligence/"
              "africa-cdc-weekly-event-based-surveillance/")
MAX_PDF = 25 * 1024 * 1024
IDSP_ID = re.compile(r"\b[A-Z0-9]{2,5}/[A-Z0-9-]{2,12}/20\d{2}/\d{1,2}/\d{1,4}\b")


def html(response):
    return BeautifulSoup(response.content, "html.parser")


def pdf_pages(response, parse_page, limit=None):
    if not response.content.startswith(b"%PDF-") or len(response.content) > MAX_PDF:
        raise SourceError("Expected a PDF within the 25 MiB parser limit")
    try:
        with pdfplumber.open(io.BytesIO(response.content)) as pdf:
            return [parse_page(page) for page in pdf.pages[:limit]]
    except (PDFException, PSException, OSError, ValueError) as error:
        raise SourceError(f"Invalid or unsupported PDF: {type(error).__name__}") from error


def ecdc_topics(pages):
    text = "\n".join(pages)
    content = re.search(r"(?:this week.s topics|table of contents)\s*(.*?)(?:executive summary|\Z)",
                        text, re.IGNORECASE | re.DOTALL)
    if not content:
        raise SourceError("ECDC PDF has no readable topics section")
    topics = re.split(r"(?m)^\s*\d+\.\s+", content[1])
    if len(topics) <= 1:
        raise SourceError("ECDC PDF topics are not numbered")
    return [" ".join(topic.split()) for topic in topics[1:] if diseases(topic)]


def card_date(anchor):
    for ancestor in anchor.parents:
        times = ancestor.select("time[datetime]")
        if len(times) > 1:
            return None
        if times:
            return date.fromisoformat(times[0]["datetime"][:10])
    return None


def ecdc_cards(client, url, selector, start):
    visited = set()
    while url and url not in visited:
        visited.add(url)
        response = get(client, url)
        page = html(response)
        entries = []
        for anchor in page.select(selector):
            target = same_site(str(response.url), anchor["href"])
            published = card_date(anchor)
            if target and published:
                entries.append((target, published, anchor.get_text(" ", strip=True)))
        if not entries:
            raise SourceError("No dated ECDC cards found")
        yield response, entries
        if min(published for _, published, _ in entries) <= start:
            return
        next_page = page.select_one('a[rel="next"], a[title="Go to next page"], .pager__item--next a')
        if not next_page:
            next_page = next((a for a in page.select('a[href*="page="]')
                              if a.get_text(" ", strip=True).startswith("Next")), None)
        url = same_site(str(response.url), next_page["href"]) if next_page else None
    raise SourceError("ECDC archive ended before the requested start")


def ecdc(client, start, end):
    if end >= ECDC_TRANSITION:
        first = max(start, ECDC_TRANSITION)
        for response, entries in ecdc_cards(client, ECDC_DAILY, '.ecdc-card__title a[href*="/public-health-events/"]', first):
            for target, published, title in entries:
                if first <= published <= end and diseases(title):
                    yield make_document(response, "ecdc", target, published, target, title,
                                        publisher="ECDC", language="en")
    if start < ECDC_TRANSITION:
        failed = []
        for _, entries in ecdc_cards(client, ECDC_WEEKLY, '.ecdc-card__title a[href*="threats-report"]', start):
            for target, published, _ in entries:
                if not start <= published <= min(end, ECDC_TRANSITION - timedelta(days=1)):
                    continue
                try:
                    detail = get(client, target)
                    anchor = html(detail).select_one('article a[href$=".pdf"][href*="threat"]')
                    pdf_url = same_site(target, anchor["href"]) if anchor else None
                    if not pdf_url:
                        raise SourceError("ECDC report lacks a PDF link")
                    pdf = get(client, pdf_url)
                    pages = pdf_pages(pdf, lambda page: page.extract_text() or "", limit=3)
                    topics = ecdc_topics(pages)
                    for index, title in enumerate(topics):
                        yield make_document(pdf, "ecdc", f"{target}#{index}", published, target, title,
                                            publisher="ECDC", language="en")
                except (SourceError, httpx.HTTPError):
                    failed.append(str(published))
        if failed:
            raise SourceError(f"Unreadable ECDC reports on {', '.join(failed)}")


def idsp_rows(pages):
    output = []
    for page in pages:
        heading = next((line for line in page.splitlines() if "Unique ID" in line and "Disease" in line), "")
        if not heading:
            continue
        disease_column = heading.index("Disease")
        state_column = heading.index("Name of District")
        for block in re.split(rf"(?m)(?=^\s*{IDSP_ID.pattern})", page)[1:]:
            lines = block.strip("\n").splitlines()
            record_id = IDSP_ID.search(lines[0])
            if record_id is None:
                continue
            # PDF layout places disease just before the two integer columns.
            counts = re.search(r"\s(\d{1,6})\s+(\d{1,6})\s+(?=\d{1,2}[-/.]|[-–]|Not)", lines[0])
            if not counts or counts.start() < disease_column - 4:
                continue
            first_line = lines[0][disease_column - 3:counts.start()].strip()
            continuation = [line[disease_column - 5:counts.start() + 1].strip() for line in lines[1:7]]
            title = " ".join(piece for piece in [first_line, *continuation] if piece)
            if not diseases(title):
                continue
            state = " ".join(line[record_id.end():state_column].strip() for line in lines[:3])
            output.append((record_id[0], title, admin_area(state, "IND"), *counts.groups()))
    if not output and not any("Unique ID" in page or "NIL outbreak" in page for page in pages):
        raise SourceError("IDSP PDF has no readable outbreak table")
    return output


def idsp(client, start, end):
    index = get(client, IDSP)
    paths = set()
    for anchor in html(index).select('a[href*="/weekly_outbreaks/"][href$=".pdf"]'):
        target = same_site(IDSP, anchor["href"])
        if target:
            paths.add(target)
    if not paths:
        raise SourceError("No PDF links found in the IDSP archive")
    failures = []
    for url in sorted(paths):
        # Recent filenames have unix upload dates. Untimestamped historical reports require
        # separately verified availability and can be imported through the data-layer envelope.
        stamp = re.search(r"(?:^|[/_])(1[6-9]\d{8})(?=[_.])", url)
        if not stamp:
            continue
        nominal = datetime.fromtimestamp(int(stamp[1]), UTC).date()
        if not start <= nominal <= end:
            continue
        edition = re.search(r"/(20\d{2})/(?:\d+_)?week(\d{1,2})", url, re.IGNORECASE)
        if edition:
            try:
                week_end = date.fromisocalendar(int(edition[1]), int(edition[2]), 7)
            except ValueError:
                continue
            if nominal - week_end > timedelta(days=28):
                continue
        try:
            response = get(client, url)
            modified = response.headers.get("Last-Modified")
            published = max(nominal, parsedate_to_datetime(modified).date()) if modified else nominal
            if not start <= published <= end:
                continue
            pages = pdf_pages(response, lambda page: page.extract_text(layout=True) or "")
            for native_id, title, state, cases, deaths in idsp_rows(pages):
                yield make_document(response, "idsp", native_id, published, url, title, country="IND",
                                    admin1=state, snippet=f"{cases} cases; {deaths} deaths", publisher="India IDSP",
                                    language="en")
        except (SourceError, httpx.HTTPError, ValueError):
            failures.append(url.rsplit("/", 1)[-1])
    if failures:
        raise SourceError(f"Unreadable IDSP PDFs: {', '.join(failures)}")


def africa_cdc(client, start, end):
    # Include the previous month for PDFs attached after their issue week.
    month = (start.replace(day=1) - timedelta(days=1)).replace(day=1)
    failures = []
    while month <= end:
        slug = month.strftime("%B-%Y").lower()
        month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        target = f"https://africacdc.org/download/africa-cdc-epidemic-intelligence-weekly-report-{slug}/"
        try:
            report = get(client, target)
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                failures.append(f"{slug}: HTTP {error.response.status_code}")
            continue
        anchors = html(report).select('a[href*="filename="][href*=".pdf"], a[href$=".pdf"]')
        for anchor in anchors:
            pdf_url = same_site(target, anchor["href"])
            if not pdf_url:
                continue
            query = parse_qs(urlsplit(pdf_url).query)
            filename = query.get("filename", [urlsplit(pdf_url).path.rsplit("/", 1)[-1]])[0]
            issue = re.search(r"(\d{1,2})[-_ ]([A-Za-z]{3,9})[-_ ](20\d{2})", filename)
            if not issue:
                continue
            published = datetime.strptime("-".join((issue[1], issue[2][:3], issue[3])), "%d-%b-%Y").date()
            stamp = query.get("ind", [""])[0]
            if stamp.isdecimal() and len(stamp) == 13:
                published = max(published, datetime.fromtimestamp(int(stamp) / 1000, UTC).date())
            if not start <= published <= end:
                continue
            try:
                pdf = get(client, pdf_url)
                pages = pdf_pages(pdf, lambda page: page.extract_text() or "")
                if not any(pages):
                    raise SourceError("Africa CDC PDF has no readable text")
                for index, line in enumerate("\n".join(pages).splitlines()):
                    if diseases(line):
                        yield make_document(pdf, "africa_cdc", f"{filename}#{index}", published, target,
                                            line.strip(), publisher="Africa CDC", language="en")
            except (SourceError, httpx.HTTPError):
                failures.append(filename)
    if failures:
        raise SourceError(f"Unavailable Africa CDC reports: {', '.join(failures)}")
