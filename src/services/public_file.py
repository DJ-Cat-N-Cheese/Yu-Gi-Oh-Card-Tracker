"""Fetches one file from an address a person typed in, by the rules of ``remote_picture``: public addresses only, every
redirect is checked, and size and time have a limit. A site that refuses the app is left alone for a day."""

from __future__ import annotations

import asyncio
from typing import Any, NamedTuple, Optional

import aiohttp
from yarl import URL

from src.services.async_utils import io_bound
from src.services.remote_picture import MAX_REDIRECTS, PictureNotFetched, _cause, _checked, public_connector
from src.services.sources import app_user_agent, refused_until, remember_refusal

TIMEOUT_SECONDS = 60.0
MAX_BYTES = 60 * 1024 * 1024
MOVED = (301, 302, 303, 307, 308)
_CHALLENGES = (b"cf-browser-verification", b"just a moment...", b"attention required! | cloudflare",
               b"checking your browser before accessing", b"enable javascript and cookies to continue")


class NotFetched(ValueError):
    """Says in one sentence why there is no file. ``refused``: the site does not want to be asked by programs."""

    def __init__(self, message: str, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused


class PublicFile(NamedTuple):
    content: bytes
    url: str  # where it was in the end


def site_of(url: str) -> str:
    return URL(url).host or "an address"


def _refused(until: Optional[str] = None) -> NotFetched:
    return NotFetched("This site refuses programs. Save the page or file in your browser and import it from there."
                      + (f" It is not asked again before {until}." if until else ""), refused=True)


async def fetch(address: str) -> PublicFile:
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            return await _fetch(address.strip())
    except TimeoutError as error:
        raise NotFetched("The website took too long to answer.") from error


async def _fetch(address: str) -> PublicFile:
    # trust_env stays off: a proxy would resolve the name itself.
    async with aiohttp.ClientSession(connector=public_connector(), timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
                                     cookie_jar=aiohttp.DummyCookieJar(), headers={"User-Agent": app_user_agent()}) as session:
        try:
            url = URL(address)
            for _ in range(MAX_REDIRECTS + 1):
                url = _checked(url)
                if until := await io_bound(refused_until, str(url)):
                    raise _refused(until)
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in MOVED and response.headers.get("Location"):
                        url = url.join(URL(response.headers["Location"]))
                        continue
                    return PublicFile(await _content(url, response), str(url))
        except (NotFetched, TimeoutError):
            raise
        except PictureNotFetched as error:
            raise NotFetched(str(error)) from error
        except (aiohttp.ClientError, OSError, ValueError) as error:
            refusal = _cause(error)
            raise NotFetched(str(refusal) if refusal else "Nothing could be loaded from this address.") from error
    raise NotFetched("The address leads on to too many others.")


async def _content(url: URL, response: Any) -> bytes:
    if response.status in (401, 403, 429) or "challenge" in response.headers.get("cf-mitigated", "").lower():
        await io_bound(remember_refusal, str(url), response.status)
        raise _refused()
    chunks, size = [], 0
    if response.status == 200:
        async for chunk in response.content.iter_chunked(256 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise NotFetched(f"The file is larger than {MAX_BYTES // 1024 ** 2} MB.")
            chunks.append(chunk)
    content = b"".join(chunks)
    if any(mark in content[:64 * 1024].lower() for mark in _CHALLENGES):
        await io_bound(remember_refusal, str(url), response.status)
        raise _refused()
    if response.status != 200:
        raise NotFetched(f"The website answered with an error ({response.status}).")
    if not content.strip():
        raise NotFetched("The website sent an empty file.")
    return content
