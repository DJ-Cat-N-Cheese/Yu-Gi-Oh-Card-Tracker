import unittest
from unittest.mock import MagicMock, patch, AsyncMock
import asyncio
import sys
import os

# Add src to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from src.services import deck_import_service
from src.services.deck_import_service import fetch_ygoprodeck_deck

class TestDeckImport(unittest.IsolatedAsyncioTestCase):
    async def test_import_success(self):
        url = "https://ygoprodeck.com/deck/test-deck-123"

        html_content = """
        <html>
            <head>
                <title>Test Deck Name - YGOPRODeck</title>
            </head>
            <body>
                <script>
                    var maindeckjs = '[123, 456, 789]';
                    var extradeckjs = '[111, 222]';
                    var sidedeckjs = '[333]';
                </script>
            </body>
        </html>
        """

        # Mock Response
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.content.read = AsyncMock(return_value=html_content.encode())
        mock_response.charset = "utf-8"

        # Mock Context Manager for session.get()
        # It needs __aenter__ and __aexit__
        get_ctx = MagicMock()
        get_ctx.__aenter__ = AsyncMock(return_value=mock_response)
        get_ctx.__aexit__ = AsyncMock(return_value=None)

        # Mock Session Instance
        # It needs __aenter__ and __aexit__ to support 'async with aiohttp.ClientSession()'
        mock_session = MagicMock()
        mock_session.get.return_value = get_ctx
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)

        # Correctly patch aiohttp.ClientSession
        # ClientSession() returns the instance, so we mock the class to return our mock_session
        with patch('aiohttp.ClientSession', return_value=mock_session):
            deck = await fetch_ygoprodeck_deck(url)

            self.assertIsNotNone(deck)
            self.assertEqual(deck.name, "Test Deck Name")
            self.assertEqual(deck.main, [123, 456, 789])
            self.assertEqual(deck.extra, [111, 222])
            self.assertEqual(deck.side, [333])

    async def test_invalid_url(self):
        with self.assertRaises(ValueError):
            await fetch_ygoprodeck_deck("https://google.com")

    async def test_fetch_failure(self):
        url = "https://ygoprodeck.com/deck/fail"

        mock_response = AsyncMock()
        mock_response.status = 404

        get_ctx = MagicMock()
        get_ctx.__aenter__ = AsyncMock(return_value=mock_response)
        get_ctx.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock()
        mock_session.get.return_value = get_ctx
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)

        with patch('aiohttp.ClientSession', return_value=mock_session):
            with self.assertRaises(Exception) as cm:
                await fetch_ygoprodeck_deck(url)
            self.assertIn("Failed to fetch URL", str(cm.exception))

class _FakeResponse:
    def __init__(self, status, body=b"", location=None):
        self.status = status
        self.headers = {"Location": location} if location else {}
        self.charset = "utf-8"
        self.content = MagicMock()
        self.content.read = AsyncMock(side_effect=lambda n: body[:n])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


class _FakeSession:
    def __init__(self, responses):
        self.responses = responses
        self.requested = []

    def get(self, url, **kwargs):
        assert kwargs.get("allow_redirects") is False
        self.requested.append(url)
        return self.responses[url]


PAGE = b"<title>Deck - YGOPRODeck</title><script>var maindeckjs = '[1, 2]';</script>"


class TestFetchHardening(unittest.IsolatedAsyncioTestCase):
    """R1-03: redirects are checked before they are followed; the page size is capped."""

    async def test_redirect_to_other_host_is_refused_without_requesting_it(self):
        session = _FakeSession({"https://ygoprodeck.com/deck/x": _FakeResponse(302, location="http://127.0.0.1/admin")})
        with self.assertRaises(ValueError):
            await deck_import_service._fetch_page(session, "https://ygoprodeck.com/deck/x", {})
        self.assertEqual(session.requested, ["https://ygoprodeck.com/deck/x"])

    async def test_redirect_within_ygoprodeck_is_followed(self):
        session = _FakeSession({
            "https://ygoprodeck.com/deck/x": _FakeResponse(301, location="/deck/x-123"),
            "https://ygoprodeck.com/deck/x-123": _FakeResponse(200, PAGE),
        })
        page = await deck_import_service._fetch_page(session, "https://ygoprodeck.com/deck/x", {})
        self.assertIn("maindeckjs", page)

    async def test_http_downgrade_redirect_is_refused(self):
        session = _FakeSession({"https://ygoprodeck.com/deck/x": _FakeResponse(302, location="http://ygoprodeck.com/deck/x")})
        with self.assertRaises(ValueError):
            await deck_import_service._fetch_page(session, "https://ygoprodeck.com/deck/x", {})

    async def test_oversized_page_is_refused(self):
        big = b"x" * (deck_import_service.MAX_PAGE_BYTES + 10)
        session = _FakeSession({"https://ygoprodeck.com/deck/x": _FakeResponse(200, big)})
        with self.assertRaises(ValueError):
            await deck_import_service._fetch_page(session, "https://ygoprodeck.com/deck/x", {})

    def test_only_https_links_are_accepted(self):
        with self.assertRaises(ValueError):
            deck_import_service.validate_ygoprodeck_url("http://ygoprodeck.com/deck/x")


if __name__ == '__main__':
    unittest.main()
