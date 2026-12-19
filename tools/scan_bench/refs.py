"""Reference card images for the benchmark (#626).

The labelled set is ``data/scans/raw_images/<card_id>[(n)].jpg`` (frames the user
confirmed on the Scan page). References are the catalog images in ``data/images``:
every artwork of each labelled card, plus distractors from the same sets (hard
negatives with the same frame colours and era). Missing images are fetched through
the app's own image manager (images.ygoprodeck.com), two at a time.

    python -m tools.scan_bench.refs --max-downloads 300
"""
import argparse
import asyncio
import os
import random
import re
from typing import Dict, List, Set

RAW_DIR = os.path.join("data", "scans", "raw_images")
IMAGES_DIR = os.path.join("data", "images")


def labelled_frames(raw_dir: str = RAW_DIR) -> List[tuple]:
    """``[(path, card_id)]`` for every labelled frame (``123.jpg``, ``123(1).jpg``)."""
    out = []
    for name in sorted(os.listdir(raw_dir)):
        m = re.match(r"^(\d+)(?:\(\d+\))?\.(?:jpe?g|png)$", name, re.I)
        if m:
            out.append((os.path.join(raw_dir, name), int(m.group(1))))
    return out


def plan(cards: Dict[int, object], labelled: Set[int], max_downloads: int, seed: int = 626) -> Dict[int, str]:
    """``{image_id: url}`` to fetch: all artworks of the labelled cards, then same-set distractors."""
    def images(card):
        return {img.id: img.image_url for img in (card.card_images or []) if img.image_url}

    want: Dict[int, str] = {}
    for cid in sorted(labelled):
        if cid in cards:
            want.update(images(cards[cid]))
    sets = {s.set_code.split("-")[0] for cid in labelled if cid in cards for s in (cards[cid].card_sets or []) if s.set_code}
    pool = sorted(c.id for c in cards.values() if c.id not in labelled
                  and any((s.set_code or "").split("-")[0] in sets for s in (c.card_sets or [])))
    random.Random(seed).shuffle(pool)
    for cid in pool:
        if len(want) >= max_downloads:
            break
        img = (cards[cid].card_images or [None])[0]
        if img and img.image_url:
            want.setdefault(img.id, img.image_url)
    return {iid: url for iid, url in want.items() if not os.path.exists(os.path.join(IMAGES_DIR, f"{iid}.jpg"))}


async def main(max_downloads: int) -> None:
    from src.services.image_manager import image_manager
    from src.services.ygo_api import ygo_service

    cards = {c.id: c for c in await ygo_service.load_card_database("en")}
    labelled = {cid for _, cid in labelled_frames()}
    missing = [cid for cid in labelled if cid not in cards]
    todo = plan(cards, labelled, max_downloads)
    print(f"{len(labelled)} labelled cards ({len(missing)} not in the catalog: {missing}); downloading {len(todo)}")
    await image_manager.download_batch(todo, concurrency=2)
    print(f"{len(os.listdir(IMAGES_DIR))} images in {IMAGES_DIR}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-downloads", type=int, default=300)
    asyncio.run(main(ap.parse_args().max_downloads))
