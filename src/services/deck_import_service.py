import asyncio
import aiohttp
import re
import json
import logging
import html
from typing import Optional
from urllib.parse import urljoin, urlsplit
from src.core.models import Deck
from src.services.sources import app_user_agent, refused_until, remember_refusal

logger = logging.getLogger(__name__)

YGOPRODECK_HOSTS = {"ygoprodeck.com", "www.ygoprodeck.com"}
FETCH_TIMEOUT_SECONDS = 20
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _allowed_https(url: str) -> bool:
    parts = urlsplit(url)
    return (parts.scheme == "https" and (parts.hostname or "").lower() in YGOPRODECK_HOSTS
            and not parts.username and not parts.password and parts.port in (None, 443))


def validate_ygoprodeck_url(url: str) -> str:
    """Accept only https links to a deck page on ygoprodeck.com (no other hosts)."""
    raw = str(url or "").strip()
    if not _allowed_https(raw) or not urlsplit(raw).path.lower().startswith("/deck/"):
        raise ValueError("Invalid URL. Must be an https://ygoprodeck.com/deck/... link.")
    return raw


async def _fetch_page(session, url: str, headers: dict) -> str:
    """GET ``url`` following at most 3 redirects, each checked against the host
    allow-list before it is requested, and read at most 2 MB."""
    for _ in range(MAX_REDIRECTS + 1):
        async with session.get(url, headers=headers, allow_redirects=False) as response:
            if response.status in REDIRECT_STATUSES:
                location = response.headers.get("Location") or ""
                next_url = urljoin(url, location)
                if not _allowed_https(next_url):
                    raise ValueError("YGOPRODeck redirected to another site")
                url = next_url
                continue
            if response.status in (401, 403):
                await asyncio.to_thread(remember_refusal, url, response.status)
            if response.status != 200:
                raise Exception(f"Failed to fetch URL: Status {response.status}")
            body = await response.content.read(MAX_PAGE_BYTES + 1)
            if len(body) > MAX_PAGE_BYTES:
                raise ValueError("YGOPRODeck page is too large")
            return body.decode(response.charset or "utf-8", errors="replace")
    raise ValueError("Too many redirects from YGOPRODeck")


async def fetch_ygoprodeck_deck(url: str) -> Optional[Deck]:
    """
    Fetches a deck from a YGOPRODeck URL.
    Parses the HTML to extract the deck name and card IDs.
    """
    url = validate_ygoprodeck_url(url)

    headers = {"User-Agent": app_user_agent()}

    try:
        until = await asyncio.to_thread(refused_until, url)
        if until:
            raise ValueError(f"YGOPRODeck does not let the app read its pages. It is not asked again before {until}.")
        timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            content = await _fetch_page(session, url, headers)

        # Extract Title
        title_match = re.search(r'<title>(.*?) - YGOPRODeck</title>', content)
        if title_match:
            name = html.unescape(title_match.group(1)).strip()
        else:
            name = "Imported Deck"

        # Extract Deck Data (JSON arrays in JS variables)
        main_match = re.search(r"var maindeckjs = '(\[.*?\])';", content)
        extra_match = re.search(r"var extradeckjs = '(\[.*?\])';", content)
        side_match = re.search(r"var sidedeckjs = '(\[.*?\])';", content)

        if not main_match:
             raise Exception("Could not find deck data in page source.")

        main_ids = json.loads(main_match.group(1))
        extra_ids = json.loads(extra_match.group(1)) if extra_match else []
        side_ids = json.loads(side_match.group(1)) if side_match else []

        # Convert strings to integers
        main = [int(x) for x in main_ids]
        extra = [int(x) for x in extra_ids]
        side = [int(x) for x in side_ids]

        return Deck(
            name=name,
            main=main,
            extra=extra,
            side=side
        )

    except Exception as e:
        logger.error(f"Error importing deck from {url}: {e}")
        raise e
