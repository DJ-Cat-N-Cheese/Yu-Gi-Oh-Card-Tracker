"""A site with pictures that takes every connection and never answers must not hold the pages of the app."""

import asyncio
import time

import aiohttp
import pytest

from src.services import remote_picture
from src.services.image_manager import image_manager
from src.services.ygo_api import ygo_service
from src.web import media
from tests.test_web_app import JPEG, make_card

LONGEST = 4.0  # seconds that a page may wait


class Site:
    """On this computer. Answers with a picture once ``speaks`` is set."""

    def __init__(self):
        self.asked, self.speaks = [], asyncio.Event()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._one, "127.0.0.1", 0)
        self.address = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *_):
        self.speaks.set()
        media.missing_pictures._later.clear()
        await asyncio.gather(*media.missing_pictures._running.values(), return_exceptions=True)
        self.server.close()

    async def _one(self, reader, writer):
        self.asked.append((await reader.readuntil(b"\r\n\r\n")).split()[1].decode())
        await self.speaks.wait()
        writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(PICTURE) + PICTURE)
        await writer.drain()
        writer.close()


def _picture():
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (300, 400), "red").save(out, "PNG")
    return out.getvalue()


PICTURE = _picture()


@pytest.fixture
def folders(tmp_path, monkeypatch):
    for name in ("images_dir", "sets_dir", "flags_dir"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(image_manager, name, str(tmp_path / name))
    monkeypatch.setattr(media, "missing_pictures", media.MissingPictures())
    monkeypatch.setattr(remote_picture, "public_connector", aiohttp.TCPConnector)  # the stand-in is on this computer
    return tmp_path


async def _sets(site, monkeypatch):
    async def info(code):
        return {"code": code, "id": code, "image": f"{site.address}/{code}.png"}

    async def none():
        return []

    monkeypatch.setattr(ygo_service, "get_set_info", info)
    monkeypatch.setattr(ygo_service, "get_all_sets_info", none)
    return lambda code: media.set_pictures.shown_path(code, media.missing_pictures.fetch)


@pytest.mark.asyncio
async def test_a_silent_site_holds_no_page_and_its_pictures_come_later(folders, monkeypatch):
    async with Site() as site:
        shown = await _sets(site, monkeypatch)
        began = time.monotonic()
        # As many as a browser has connections, then everything else that it scrolled past, then the same ones again.
        first = await asyncio.wait_for(asyncio.gather(*(shown(f"A{n}") for n in range(6))), LONGEST)
        rest = await asyncio.wait_for(asyncio.gather(*(shown(f"B{n}") for n in range(100)), shown("A1")), 0.5)
        assert set(first + rest) == {None} and time.monotonic() - began < LONGEST
        assert sorted(site.asked) == [f"/A{n}.png" for n in range(6)]  # nothing new while it is silent, nothing twice

        site.speaks.set()
        await asyncio.gather(*media.missing_pictures._running.values())
        while media.missing_pictures._running:  # it speaks again: what was wanted meanwhile comes too, up to a limit
            await asyncio.gather(*media.missing_pictures._running.values())
        assert len(site.asked) == len(set(site.asked)) == 6 + media.MOST_LATER
        assert await shown("A1") and await shown("B1") and len(site.asked) == 6 + media.MOST_LATER


@pytest.mark.asyncio
async def test_one_large_picture_does_not_make_a_site_silent(folders, monkeypatch):
    monkeypatch.setattr(media, "PATIENCE_SECONDS", 0.2)
    fetcher, slow = media.MissingPictures(), asyncio.Event()

    async def large():
        await slow.wait()

    async def quick():
        await asyncio.sleep(0.01)
        return "path"

    waiting = asyncio.create_task(fetcher.fetch("large", large, "https://a.test/1"))
    await asyncio.sleep(0.05)
    assert await fetcher.fetch("one", quick, "https://a.test/2") == "path"
    assert await waiting is None
    assert await fetcher.fetch("two", quick, "https://a.test/3") == "path"
    slow.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["path", None])
async def test_a_site_is_silent_only_after_two_pictures_in_a_row_without_an_answer(folders, monkeypatch, answer):
    """``None``: the site says that there is no such picture, which is an answer too."""
    monkeypatch.setattr(media, "PATIENCE_SECONDS", 0.05)
    fetcher, never = media.MissingPictures(), asyncio.Event()

    async def slow():
        await never.wait()

    async def quick():
        return "path"

    async def answers():
        return answer

    for _ in range(2):  # the page asks for the same one again
        assert await fetcher.fetch("slow", slow, "https://a.test/1") is None
    assert await fetcher.fetch("one", quick, "https://a.test/2") == "path"
    assert await fetcher.fetch("slow2", slow, "https://a.test/3") is None
    assert await fetcher.fetch("two", answers, "https://a.test/4") == answer
    assert await fetcher.fetch("slow3", slow, "https://a.test/5") is None
    assert await fetcher.fetch("three", quick, "https://a.test/6") == "path"
    for name in ("slow4", "slow5"):
        assert await fetcher.fetch(name, slow, "https://a.test/7") is None
    assert await fetcher.fetch("four", quick, "https://a.test/8") is None  # now it is
    never.set()


@pytest.mark.asyncio
async def test_only_the_silent_site_is_left_alone_and_only_for_a_while(folders, monkeypatch):
    monkeypatch.setattr(media, "PATIENCE_SECONDS", 0.05)
    monkeypatch.setattr(media, "SILENCE_SECONDS", 0.3)
    fetcher, never = media.MissingPictures(), asyncio.Event()

    async def silent():
        await never.wait()

    async def quick():
        return "path"

    for name in ("a", "a2"):
        assert await fetcher.fetch(name, silent, "https://a.test/1") is None
    assert await fetcher.fetch("b", quick, "https://b.test/1") == "path"
    assert await fetcher.fetch("c", quick, "https://a.test/2") is None
    assert await fetcher.fetch("c", quick, "https://a.test/2", patient=True) == "path"  # work in the background goes on
    never.set()


@pytest.mark.asyncio
async def test_cards_flags_and_the_card_back_wait_no_longer_either(folders, monkeypatch):
    card, never = make_card(7, "Azure Test Dragon", alt_image=8), asyncio.Event()

    async def silent(*_args, **_more):
        await never.wait()

    async def load(language="en"):
        return [card]

    monkeypatch.setattr(ygo_service, "load_card_database", load)
    monkeypatch.setattr(ygo_service, "get_card", lambda card_id: card)
    for name in ("ensure_image", "ensure_flag_image", "ensure_card_back"):
        monkeypatch.setattr(image_manager, name, silent)
    request = type("Request", (), {"headers": {}})()
    asked = (media.card_picture(request, 7, None, "normal"), media.card_picture(request, 8, None, "large"),
             media.flag_picture(request, "de", None), media.card_back(request, None))
    answers = await asyncio.wait_for(asyncio.gather(*asked, return_exceptions=True), LONGEST)
    assert [answer.status_code for answer in answers] == [404] * 4
    # What is stored still shows.
    (folders / "images_dir" / "7.jpg").write_bytes(JPEG)
    assert (await media.card_picture(request, 7, None, "normal")).status_code == 200
    never.set()


@pytest.mark.asyncio
async def test_slow_pictures_are_all_there_when_the_page_asks_again(folders, monkeypatch):
    """20 tiles, six connections, a bit slower than the page waits: before, the last one came after 4 rounds."""
    monkeypatch.setattr(media, "PATIENCE_SECONDS", 0.25)
    fetcher, now, most = media.MissingPictures(), [], []

    async def slow():
        now.append(1)
        most.append(len(now))
        await asyncio.sleep(0.3)
        now.pop()
        return "path"

    connections = asyncio.Semaphore(6)

    async def tile(number):
        async with connections:
            return await fetcher.fetch(str(number), slow, "https://a.test/1")

    assert set(await asyncio.gather(*(tile(n) for n in range(20)))) == {None}
    while fetcher._running:
        await asyncio.gather(*fetcher._running.values())
    assert len(most) == 20 and max(most) == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["set", "card", "flag", "back"])
async def test_no_answer_at_all_is_forgotten_after_a_minute_and_a_no_after_ten(folders, monkeypatch, kind):
    from src.services import image_manager as pictures

    async with Site() as site:
        gone = site.address  # nobody listens there any more
    monkeypatch.setattr(pictures, "FLAG", gone + "/{}.png")
    monkeypatch.setattr(type(image_manager), "card_back_path", str(folders / "back.jpg"))

    async def back(_address):
        async with aiohttp.ClientSession() as session:
            try:
                await session.get(gone)
            except aiohttp.ClientError as error:
                raise remote_picture.PictureNotFetched("No picture") from error

    monkeypatch.setattr(remote_picture, "fetch_picture", back)
    download = {"set": lambda: image_manager.ensure_set_image("AAA", gone + "/a.png"), "card": lambda: image_manager.ensure_image(7, gone + "/7.jpg"),
                "flag": lambda: image_manager.ensure_flag_image("de"), "back": image_manager.ensure_card_back}[kind]
    fetcher = media.MissingPictures()
    assert await fetcher.fetch("a", download, gone) is None
    assert 50 < fetcher._failed["a"] - time.monotonic() <= media.SILENCE_SECONDS

    async def no():
        return None

    assert await fetcher.fetch("b", no, "https://b.test") is None
    assert fetcher._failed["b"] - time.monotonic() > 500
