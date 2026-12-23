import os
import aiohttp
import asyncio
from src.services.async_utils import io_bound
from src.services.image_sync import note_error
from src.services.sources import app_user_agent
import logging
from typing import Dict, List, Optional, Callable
from PIL import Image

DATA_DIR = "data"
IMAGES_DIR = os.path.join(DATA_DIR, "images")
SETS_DIR = os.path.join(DATA_DIR, "sets")
FLAGS_DIR = os.path.join(DATA_DIR, "flags")
CARD_BACK = "https://images.ygoprodeck.com/images/cards/back_high.jpg"
FLAG = "https://flagcdn.com/h24/{}.png"
TIMEOUT = aiohttp.ClientTimeout(total=30)  # for one picture

class ImageManager:
    def __init__(self, images_dir: str = IMAGES_DIR):
        self.images_dir = images_dir
        self.sets_dir = SETS_DIR
        self.flags_dir = FLAGS_DIR
        os.makedirs(self.images_dir, exist_ok=True)
        os.makedirs(self.sets_dir, exist_ok=True)
        os.makedirs(self.flags_dir, exist_ok=True)
        self.logger = logging.getLogger(__name__)

    def get_set_image_path(self, set_code: str) -> str:
        """Returns the local file path for a set image."""
        # Sanitize set code for filename
        safe_code = "".join(c for c in set_code if c.isalnum() or c in ('-', '_')).strip()
        return os.path.join(self.sets_dir, f"{safe_code}.jpg")

    def set_image_exists(self, set_code: str) -> bool:
        """Checks if the set image exists locally. Note: Does not verify resolution."""
        return os.path.exists(self.get_set_image_path(set_code))

    def check_image_resolution(self, path: str, min_height: int = 240) -> bool:
        """Checks if the image at path meets the minimum resolution requirement."""
        try:
            with Image.open(path) as img:
                width, height = img.size
                # If height is less than min_height, consider it low res
                if height < min_height:
                    return False
            return True
        except Exception as e:
            self.logger.error(f"Error checking resolution for {path}: {e}")
            return False

    async def ensure_set_image(self, set_code: str, url: str) -> Optional[str]:
        """Ensures the set image exists locally and meets resolution requirements."""
        if not url: return None
        local_path = self.get_set_image_path(set_code)

        # Check existing
        if os.path.exists(local_path):
             # Verify resolution of existing file
             is_good = await io_bound(self.check_image_resolution, local_path, 100)  # one pack of a picture can be small
             if is_good:
                 return local_path
             else:
                 self.logger.info(f"Existing image for {set_code} is low resolution (<240p). Deleting.")
                 try:
                    os.remove(local_path)
                 except OSError:
                    pass

        # Download
        from src.services.remote_picture import public_connector
        try:
            async with aiohttp.ClientSession(connector=public_connector(), timeout=TIMEOUT, headers={"User-Agent": app_user_agent()}) as session:
                # Reuse the internal downloader logic but with string ID
                async with session.get(url) as response:
                    if response.status == 200:
                        data = await response.read()
                        await io_bound(self._write_file, local_path, data)

                        # Check resolution of new file
                        is_good = await io_bound(self.check_image_resolution, local_path)
                        if not is_good:
                            self.logger.warning(f"Downloaded image for {set_code} is low resolution (<240p). Deleting.")
                            try:
                                os.remove(local_path)
                            except OSError:
                                pass
                            return None
                        from src.services import product_picture

                        await io_bound(self._write_file, local_path, await io_bound(product_picture.prepare, data))
                        return local_path
                    else:
                        self.logger.warning(f"Failed to download set image {set_code}: {response.status}")
                        return None
        except Exception as e:
            self.logger.error(f"Error downloading set image {set_code}: {e}")
            note_error(e)
            return None

    def get_local_path(self, card_id: int, high_res: bool = False) -> str:
        """Returns the local file path for a card image."""
        suffix = "_high" if high_res else ""
        return os.path.join(self.images_dir, f"{card_id}{suffix}.jpg")

    def image_exists(self, card_id: int, high_res: bool = False) -> bool:
        return os.path.exists(self.get_local_path(card_id, high_res))

    async def ensure_image(self, card_id: int, url: str, high_res: bool = False) -> str:
        """
        Ensures the image exists locally (a complete image). Downloads if missing or broken.
        Returns the local path, or None.
        """
        from src.services import image_sync

        local_path = self.get_local_path(card_id, high_res)
        if os.path.exists(local_path) and await io_bound(image_sync.file_is_valid, local_path):
            return local_path
        if not url:
            return None
        results = await image_sync.fetch_images(self.images_dir, {card_id: url}, high_res)
        return local_path if results.get(card_id) else None

    async def download_batch(self, url_map: Dict[int, str], concurrency: int = 20, progress_callback: Optional[Callable[[float], None]] = None, high_res: bool = False):
        """
        Downloads images for the given map of {card_id: url}; skips complete local images.
        Goes through the image sync's polite fetcher (#621): User-Agent, per-host limits
        (``concurrency`` is kept for callers; the host limits apply), image check, JPEG on disk.
        """
        from src.services import image_sync

        def missing() -> Dict[int, str]:
            out = {}
            for card_id, url in url_map.items():
                path = self.get_local_path(card_id, high_res)
                if url and not (os.path.exists(path) and image_sync.file_is_valid(path)):
                    out[card_id] = url
            return out

        to_download = await io_bound(missing)
        total = len(to_download)
        self.logger.info(f"Batch download requested for {len(url_map)} images. {total} need downloading.")
        if total == 0:
            if progress_callback: progress_callback(1.0)
            return
        results = await image_sync.fetch_images(self.images_dir, to_download, high_res, progress_callback)
        self.logger.info(f"Batch download complete. Downloaded {sum(results.values())} of {total} images.")

    @property
    def card_back_path(self) -> str:
        return os.path.join(DATA_DIR, "img", "card_back.jpg")

    def stored_card_back(self) -> Optional[str]:
        from src.services import image_sync

        path = self.card_back_path
        return path if os.path.isfile(path) and image_sync.file_is_valid(path) else None

    async def ensure_card_back(self) -> Optional[str]:
        """The back of a card, fetched once from the site that also has the card pictures. None: it could not be had."""
        from src.services import image_sync
        from src.services.remote_picture import fetch_picture
        from src.services.sources import source_enabled, write_atomic

        path = self.card_back_path
        if await io_bound(self.stored_card_back):
            return path
        try:
            if not await io_bound(source_enabled, "ygoprodeck"):
                return None
            picture = await io_bound(image_sync.to_jpeg, await fetch_picture(CARD_BACK))
            await io_bound(write_atomic, path, picture)
        except (ValueError, OSError) as error:
            self.logger.warning("The card back could not be fetched: %s", error)
            note_error(error)
            return None
        return path

    def _write_file(self, path: str, data: bytes):
        with open(path, 'wb') as f:
            f.write(data)

    async def download_images_batch(self, tasks: list):
        """Helper to run a batch of downloads. Deprecated but kept for compatibility."""
        await asyncio.gather(*tasks)

    def get_flag_image_path(self, country_code: str) -> Optional[str]:
        """Returns the local file path for a flag image."""
        if not country_code: return None
        return os.path.join(self.flags_dir, f"{country_code.lower()}.png")

    def get_flag_image_url(self, country_code: str) -> Optional[str]:
         """Returns the local URL for a flag image if it exists."""
         if not country_code: return None
         path = self.get_flag_image_path(country_code)
         if os.path.exists(path):
             return f"/flags/{country_code.lower()}.png"
         return None

    async def ensure_flag_image(self, country_code: str) -> Optional[str]:
        """Ensures the flag image exists locally. Downloads if missing."""
        if not country_code: return None

        local_path = self.get_flag_image_path(country_code)
        if os.path.exists(local_path):
            return local_path

        url = FLAG.format(country_code.lower())

        try:
            async with aiohttp.ClientSession(timeout=TIMEOUT, headers={"User-Agent": app_user_agent()}) as session:
                async with session.get(url) as response:
                    if response.status == 200:
                        data = await response.read()
                        await io_bound(self._write_file, local_path, data)
                        return local_path
                    else:
                        self.logger.warning(f"Failed to download flag {country_code}: {response.status}")
                        return None
        except Exception as e:
            self.logger.error(f"Error downloading flag {country_code}: {e}")
            note_error(e)
            return None

# Global instance
image_manager = ImageManager()
