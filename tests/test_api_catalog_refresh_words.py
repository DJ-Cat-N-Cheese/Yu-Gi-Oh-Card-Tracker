"""A download that gets no answer says so in words a person understands."""

import requests

from src.api.errors import install_error_handlers
from tests.api_coverage_helpers import client, env  # noqa: F401


def test_a_download_without_an_answer(client, monkeypatch):  # noqa: F811
    from src.api import routes_catalog

    async def fails(*_, **__):
        raise requests.ConnectionError("HTTPSConnectionPool(host='db.ygoprodeck.com', port=443): Max retries")

    monkeypatch.setattr(routes_catalog.ygo_service, "fetch_card_database", fails)
    answer = client.post("/api/v1/db/refresh", json={"language": "de"})
    assert (answer.status_code, answer.json()["detail"]) == (502, "YGOPRODeck did not answer, so nothing was downloaded.")


def test_a_source_that_is_left_alone_for_a_while_says_how_long(client, monkeypatch):  # noqa: F811
    from datetime import timedelta

    from src.api import routes_catalog
    from src.services.sources import PAUSED, SourceError, now

    async def paused(*_, **__):
        raise SourceError("ygoprodeck", PAUSED, now() + timedelta(minutes=4, seconds=30))

    monkeypatch.setattr(routes_catalog.ygo_service, "fetch_card_database", paused)
    install_error_handlers(client.app)
    client.app.middleware_stack = None
    answer = client.post("/api/v1/db/refresh", json={"language": "de"})
    assert (answer.status_code, answer.json()["code"], answer.json()["detail"]) == (
        503, "source_waiting", "YGOPRODeck can be asked again in 5 minutes, not before: the last try failed.")
