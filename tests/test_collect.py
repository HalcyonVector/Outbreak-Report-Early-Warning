from datetime import date

import httpx

from outbreak.collect import WHO, who
from outbreak.official import ecdc_topics, idsp_rows


def test_who_pagination_keeps_public_ids_and_metadata():
    report = {"Id": "abc", "Title": "Cholera — Kenya", "PublicationDate": "2025-01-04T08:00:00Z",
              "UrlName": "2025-don1", "Summary": "<p>Brief summary</p>"}
    calls = []

    def route(request):
        calls.append(request)
        return httpx.Response(200, json={"value": [report] if request.url.params["$skip"] == "0" else []})

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        rows = list(who(client, date(2025, 1, 4), date(2025, 1, 5)))
    assert len(calls) == 2
    assert str(calls[0].url).startswith(WHO)
    assert rows[0].available == date(2025, 1, 4)
    assert rows[0].snippet == "Brief summary"
    assert len(rows[0].raw_sha256) == 64


def test_official_pdf_extractors_use_topics_or_table_rows():
    assert ecdc_topics(["This week’s topics\n1. Cholera – Kenya\n2. Other matters\nExecutive summary"]) == [
        "Cholera – Kenya"
    ]
    idsp_page = (
        "         Unique ID.             Name of District Disease- Illness Start of   Current Status\n"
        "     AP/SRI/2026/01/01 Andhra   Sri Sathya Sai Suspected 15  0  01-01- 02-01-  Under\n"
        "                       Pradesh                 Food              2026  2026  Surveillance\n"
        "                                             Poisoning"
    )
    [row] = idsp_rows([idsp_page])
    assert row[0] == "AP/SRI/2026/01/01"
    assert "Food Poisoning" in row[1]
    assert row[2:] == ("Andhra Pradesh", "15", "0")
