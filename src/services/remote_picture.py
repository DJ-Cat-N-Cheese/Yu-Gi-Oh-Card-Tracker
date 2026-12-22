"""Fetches one picture from an address a person typed in.

The server asks for it, so the address must not reach what only the server can: other devices at home, the
server itself, or cloud services behind special addresses. Only public addresses are asked, and every redirect is
checked again.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Any, Dict, List

import aiohttp
from aiohttp.abc import AbstractResolver
from yarl import URL

from src.services.image_sync import MAX_IMAGE_BYTES, configured_user_agent

MAX_REDIRECTS = 4
TIMEOUT_SECONDS = 20.0


class PictureNotFetched(ValueError):
    """Says in one sentence why there is no picture."""


_PUBLIC_IPV6 = ipaddress.ip_network("2000::/3")  # everything given out so far; the rest wraps IPv4 or is special


def is_public(address: str) -> bool:
    try:
        found = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    embedded = getattr(found, "ipv4_mapped", None) or getattr(found, "sixtofour", None)
    if found.version == 6 and embedded is None and found not in _PUBLIC_IPV6:
        return False
    return found.is_global and not found.is_multicast and (embedded is None or is_public(str(embedded)))


class PublicResolver(AbstractResolver):
    """Resolves names to public addresses only. The connection goes to exactly these, so a second answer of the
    name server cannot lead anywhere else."""

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> List[Dict[str, Any]]:
        loop = asyncio.get_running_loop()
        found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, family=family)
        addresses = [(kind, target[0]) for kind, _, _, _, target in found]
        if not addresses or not all(is_public(address) for _, address in addresses):
            raise PictureNotFetched("This address is not on the public internet.")
        return [{"hostname": host, "host": address, "port": port, "family": kind, "proto": 0,
                 "flags": socket.AI_NUMERICHOST} for kind, address in addresses]

    async def close(self) -> None:
        pass


def _checked(url: URL) -> URL:
    """The same object goes to the HTTP library, so both read the address in the same way."""
    if url.scheme not in ("http", "https") or not url.host or url.user or url.password:
        raise PictureNotFetched("The address has to start with https:// or http://.")
    try:
        ipaddress.ip_address(url.host)
    except ValueError:
        return url
    if not is_public(url.host):  # the resolver is not asked for plain addresses
        raise PictureNotFetched("This address is not on the public internet.")
    return url


def _open_socket(address: Any) -> socket.socket:
    """The last check, on the very address the connection goes to, before anything is sent."""
    family, kind, protocol, _, target = address
    if not is_public(str(target[0])):
        raise PictureNotFetched("This address is not on the public internet.")
    return socket.socket(family, kind, protocol)


async def fetch_picture(url: str) -> bytes:
    """The content behind ``url``. Whether it is a picture is for the caller to check. All redirects together have
    ``TIMEOUT_SECONDS``."""
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            return await _fetch(url.strip())
    except TimeoutError as error:
        raise PictureNotFetched("The website took too long to answer.") from error


def public_connector() -> aiohttp.TCPConnector:
    """Reaches public addresses only, also after a redirect. For every download whose address a person or a page gave."""
    return aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False, socket_factory=lambda info: _open_socket(info))


async def _fetch(address: str) -> bytes:
    connector = public_connector()
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
    # trust_env stays off: a proxy would resolve the name itself.
    async with aiohttp.ClientSession(connector=connector, timeout=timeout, cookie_jar=aiohttp.DummyCookieJar(),
                                     headers={"User-Agent": configured_user_agent()}) as session:
        try:
            url = URL(address)
            for _ in range(MAX_REDIRECTS + 1):
                url = _checked(url)
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                        url = url.join(URL(response.headers["Location"]))
                        continue
                    if response.status != 200:
                        raise PictureNotFetched(f"The website answered with an error ({response.status}).")
                    return await _read(response)
        except PictureNotFetched:
            raise
        except TimeoutError:
            raise
        except (aiohttp.ClientError, OSError, ValueError) as error:
            refused = _cause(error)
            raise refused or PictureNotFetched("The picture could not be loaded from this address.") from error
    raise PictureNotFetched("The address leads on to too many others.")


def _cause(error: BaseException) -> PictureNotFetched | None:
    """The refusal of the resolver, which the HTTP library may wrap."""
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, PictureNotFetched):
            return seen
        seen = seen.__cause__ or seen.__context__
    return None


async def _read(response: aiohttp.ClientResponse) -> bytes:
    chunks, size = [], 0
    async for chunk in response.content.iter_chunked(64 * 1024):
        size += len(chunk)
        if size > MAX_IMAGE_BYTES:
            raise PictureNotFetched("The picture is larger than 15 MB.")
        chunks.append(chunk)
    return b"".join(chunks)
