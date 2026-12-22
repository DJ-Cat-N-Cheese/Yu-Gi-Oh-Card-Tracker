"""A picture from an address somebody typed in: the server must not be led to what only it can reach."""

import asyncio
import socket

import pytest
from aiohttp import web

from src.services import remote_picture
from src.services.remote_picture import PictureNotFetched, PublicResolver, fetch_picture, is_public


@pytest.mark.parametrize("address, public", [
    ("93.184.216.34", True), ("2606:2800:220:1::1", True),
    ("127.0.0.1", False), ("10.0.0.5", False), ("192.168.1.1", False), ("172.16.0.1", False), ("169.254.169.254", False),
    ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False), ("::1", False), ("::", False), ("fe80::1%en0", False),
    ("fd00::1", False), ("::ffff:192.168.1.1", False), ("::ffff:127.0.0.1", False), ("64:ff9b::7f00:1", False),
    ("2002:c0a8:0101::1", False), ("no address", False),
])
def test_what_counts_as_public(address, public):
    assert is_public(address) is public


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/a.png", "http://[::1]/a.png", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data",
    "file:///etc/passwd", "ftp://example.com/a.png", "/a.png", "", "http://", "http://user:pw@example.com/a.png",
    "http://[::ffff:10.0.0.1]/", "http://example.com:99999/", "http://localhost/a.png",
    "http://2130706433/a.png", "http://0x7f.1/a.png",  # other ways to write 127.0.0.1
])
def test_addresses_that_are_refused(url):
    with pytest.raises(PictureNotFetched):
        asyncio.run(fetch_picture(url))


def _run(handler, steps, monkeypatch):
    """Run a website on this computer that the resolver treats as a public one."""
    async def go():
        app = web.Application()
        app.router.add_get("/{name}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        async def resolve(self, host, port=0, family=socket.AF_INET):
            if host != "pictures.test":
                return await original(self, host, port, family)
            return [{"hostname": host, "host": "127.0.0.1", "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]
        original = PublicResolver.resolve
        monkeypatch.setattr(PublicResolver, "resolve", resolve)
        try:
            return await steps(f"http://pictures.test:{port}")
        finally:
            await runner.cleanup()
    return asyncio.run(go())


async def _site(request):
    name = request.match_info["name"]
    if name == "picture":
        return web.Response(body=b"picture")
    if name == "large":
        return web.Response(body=b"x" * 2000)
    if name == "missing":
        return web.Response(status=404)
    if name == "again":
        raise web.HTTPFound("/again")
    return web.Response(status=302, headers={"Location": {
        "moved": "/picture", "inside": "http://127.0.0.1/secret", "name": "http://localhost/secret",
        "file": "file:///etc/passwd"}[name]})


def test_a_picture_is_loaded_also_after_a_redirect(monkeypatch):
    async def steps(site):
        return await fetch_picture(f"{site}/picture"), await fetch_picture(f"{site}/moved")
    assert _run(_site, steps, monkeypatch) == (b"picture", b"picture")


@pytest.mark.parametrize("name", ["inside", "name", "file", "again", "missing", "large"])
def test_what_a_website_cannot_make_the_server_do(name, monkeypatch):
    monkeypatch.setattr(remote_picture, "MAX_IMAGE_BYTES", 1000)

    async def steps(site):
        with pytest.raises(PictureNotFetched):
            await fetch_picture(f"{site}/{name}")
    _run(_site, steps, monkeypatch)


def test_one_private_answer_of_the_name_server_is_enough_to_refuse(monkeypatch):
    async def go():
        async def answer(*args, **kwargs):
            return [(socket.AF_INET, 1, 6, "", ("93.184.216.34", 80)), (socket.AF_INET, 1, 6, "", ("10.0.0.1", 80))]
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", answer)
        with pytest.raises(PictureNotFetched):
            await PublicResolver().resolve("mixed.example", 80)
    asyncio.run(go())
