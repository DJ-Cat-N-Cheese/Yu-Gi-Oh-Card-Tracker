"""A download that gets no answer says so in words a person understands."""

import requests

from tests.api_coverage_helpers import client, env  # noqa: F401


def test_a_download_without_an_answer(client, monkeypatch):  # noqa: F811
    from src.api import routes_catalog

    async def fails(*_, **__):
        raise requests.ConnectionError("HTTPSConnectionPool(host='db.ygoprodeck.com', port=443): Max retries")

    monkeypatch.setattr(routes_catalog.ygo_service, "fetch_card_database", fails)
    answer = client.post("/api/v1/db/refresh", json={"language": "de"})
    assert (answer.status_code, answer.json()["detail"]) == (502, "YGOPRODeck did not answer, so nothing was downloaded.")
