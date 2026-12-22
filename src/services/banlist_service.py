import hashlib
import os
import json
import requests
import logging
from src.core import audit_snapshots
from src.core.file_locks import lock_for
from src.core.seen import ChangedMeanwhile
from src.services.async_utils import io_bound
from src.services.sources import SOURCES, SourceError, app_user_agent, now, reason, refused_until, remember_refusal, source_enabled
from src.services.update_scheduler import Job
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta
import re
import email.utils
from urllib.parse import urlsplit
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)

# Determine paths relative to project root, similar to other services
# Assuming running from root, or standard structure
DATA_DIR = os.path.join(os.getcwd(), "data")
BANLIST_DIR = os.path.join(DATA_DIR, "banlists")
API_URL = "https://db.ygoprodeck.com/api/v7/cardinfo.php"
GENESYS_URL = "https://www.yugioh-card.com/en/genesys/"

KONAMI_OFF = "Konami is switched off in the automatic updates, so its page was not asked"

ANY = object()  # whatever is there is replaced


def revision_of(content: Dict[str, Any]) -> str:
    """Names exactly this content of a list."""
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:16]


class BanlistService:
    def __init__(self):
        self._fetched = False
        self.problems: List[str] = []  # sites that refused the app in the last fetch
        self._ensure_directory()

    def _request(self, method, url: str):
        """One request under the app's own name. A site that refused it is not asked again for a day."""
        host = urlsplit(url).hostname
        if host in SOURCES["konami"].hosts and not source_enabled("konami"):
            return self._refuse(KONAMI_OFF)
        until = refused_until(url)
        if not until:
            response = method(url, headers={"User-Agent": app_user_agent()}, timeout=60)
            if response.status_code not in (401, 403):
                return response
            until = remember_refusal(url, response.status_code)
        self._refuse(f"{host} refused the app and is not asked again before {until}")

    def _refuse(self, problem: str):
        if problem not in self.problems:
            self.problems.append(problem)
        raise ConnectionError(problem)

    def _not_read(self, name: str, error: Optional[Exception] = None):
        if str(error) not in self.problems:  # a refusal is noted already
            self.problems.append(f"{name}: {reason(error) if error else 'No answer'}")

    async def fetch_as_job(self, progress=lambda _: None) -> Dict[str, Optional[str]]:
        """The job of the automatic updates: the newest date of each official list."""
        from src.services.deck_rules import OFFICIAL, ban_lists

        await self.fetch_default_banlists()
        problems = [problem for problem in self.problems if problem != KONAMI_OFF]  # that is a choice, not a failure
        if problems:
            raise SourceError("Ban lists", "; ".join(problems), now() + timedelta(hours=6))
        lists = await io_bound(ban_lists.all)
        return {entry.family: entry.date for entry in lists if entry.newest and not entry.own and entry.family in OFFICIAL}

    def jobs(self) -> List[Job]:
        return [Job("ban_lists", "Ban lists", "ygoprodeck", timedelta(days=7), self.fetch_as_job)]

    def _ensure_directory(self):
        if not os.path.exists(BANLIST_DIR):
            try:
                os.makedirs(BANLIST_DIR)
            except OSError as e:
                logger.error(f"Failed to create banlist directory: {e}")

    async def fetch_default_banlists(self):
        """Downloads TCG, OCG, Goat, and Genesys banlists."""
        # Force fetch whenever requested, ignore previous fetched state for explicit user action
        # if self._fetched: return

        logger.info("Fetching default banlists...")
        self.problems = []
        await self._fetch_and_save("TCG", "tcg")
        await self._fetch_and_save("OCG", "ocg")
        await self._fetch_and_save("Goat", "goat")
        await self.fetch_genesys_banlist()
        self._fetched = True
        logger.info("Default banlists fetch complete.")

    async def get_tcg_effective_date(self) -> Optional[str]:
        """Scrapes the official TCG Limited list page to find the effective date."""
        try:
            url = "https://www.yugioh-card.com/en/limited/"
            response = await io_bound(self._request, requests.get, url)
            if response.status_code == 200:
                # Look for link format: list_YYYY-MM-DD
                # Pattern: list_(\d{4}-\d{2}-\d{2})
                match = re.search(r'list_(\d{4}-\d{2}-\d{2})', response.text)
                if match:
                    return match.group(1)
            else:
                logger.warning(f"Failed to fetch TCG page for date check: {response.status_code}")
        except Exception as e:
            logger.error(f"Error checking TCG date: {e}")
        return None

    async def get_genesys_effective_date(self) -> Optional[str]:
        """Checks the Genesys page Last-Modified header or content."""
        try:
            # Use HEAD request to get headers first, or GET if we need content anyway
            # Since fetch_genesys_banlist calls GET, we can just do it there, but helper is nice.
            response = await io_bound(self._request, requests.head, GENESYS_URL)
            if response.status_code == 200:
                last_modified = response.headers.get("Last-Modified")
                if last_modified:
                    # Parse GMT date
                    # e.g. Fri, 06 Feb 2026 02:55:54 GMT
                    dt = email.utils.parsedate_to_datetime(last_modified)
                    return dt.strftime("%Y-%m-%d")
        except Exception as e:
            logger.error(f"Error checking Genesys date: {e}")
        return None

    async def _get_latest_banlist_date(self, name: str, current_cards: Dict[str, str]) -> Optional[str]:
        """
        Checks for existing banlists of the given name.
        If the latest one has the same content, returns its date.
        Otherwise returns None.
        """
        if not os.path.exists(BANLIST_DIR):
            return None

        files = [f for f in os.listdir(BANLIST_DIR) if f.startswith(name + "_") and f.endswith(".json")]
        if not files:
            return None

        # Sort by date (assuming format Name_YYYY-MM-DD.json)
        # We can just sort strings, YYYY-MM-DD sorts correctly.
        files.sort(reverse=True)
        latest_file = files[0]

        try:
            content = await io_bound(self._read_json, os.path.join(BANLIST_DIR, latest_file))
            existing_cards = content.get("cards", {})
            if existing_cards == current_cards:
                 # Extract date from filename
                 # name_YYYY-MM-DD.json
                 # Remove name_ and .json
                 prefix = name + "_"
                 if latest_file.startswith(prefix):
                     date_part = latest_file[len(prefix):-5]
                     return date_part
        except Exception as e:
            logger.error(f"Error checking latest banlist {latest_file}: {e}")

        return None

    async def _fetch_and_save(self, name: str, api_param: str):
        try:
            url = f"{API_URL}?banlist={api_param}"
            # Use io_bound for network request to avoid blocking main thread
            response = await io_bound(self._request, requests.get, url)

            if response.status_code == 200:
                data = response.json()
                ban_map = {}

                key = f"ban_{api_param}"

                for card in data.get('data', []):
                    # API response structure for banlist_info
                    info = card.get('banlist_info', {})
                    status = info.get(key)

                    if status:
                         ban_map[str(card['id'])] = status

                if ban_map:
                    # Determine date
                    date_str = None

                    if name == "TCG":
                        date_str = await self.get_tcg_effective_date()
                        if not date_str:
                             logger.warning("Could not determine TCG banlist date. Using fallback.")

                    elif name == "Goat":
                        date_str = "2005-04-01"

                    # For OCG, we stick to fallback for now as scraping is unreliable without proper proxy/headers

                    if not date_str:
                         # Check if content matches latest existing file to avoid duplicate dates
                         date_str = await self._get_latest_banlist_date(name, ban_map)

                    if not date_str:
                         now = datetime.now()
                         date_str = now.strftime("%Y-%m-01")

                    await self.save_banlist(name, ban_map, date=date_str)
                    logger.info(f"Updated banlist: {name} ({len(ban_map)} cards) - Date: {date_str}")
                else:
                    logger.warning(f"No cards found for banlist {name}")
            else:
                logger.error(f"Failed to fetch {name} banlist: {response.status_code}")
                self._not_read(name)
        except Exception as e:
            logger.error(f"Error fetching {name} banlist: {e}")
            self._not_read(name, e)

    async def fetch_genesys_banlist(self):
        """Fetches and parses the Genesys Points list."""
        logger.info("Fetching Genesys banlist...")
        try:
            # 1. Fetch HTML content
            response = await io_bound(self._request, requests.get, GENESYS_URL)
            if response.status_code != 200:
                logger.error(f"Failed to fetch Genesys page: {response.status_code}")
                self._not_read("Genesys")
                return

            text = response.text

            # 2. Parse Text
            # We look for the table structure: "Card Name" ... "Points"
            # Since we only get raw HTML/Text, and view_text_website gave us a clean table representation,
            # we rely on regex pattern matching for lines that look like card entries.
            # However, requests.get returns HTML. We need to be careful.
            # Or we can treat the whole page text.
            # Simpler approach: Locate the table rows.
            # Structure usually: <tr><td>Name</td><td>Points</td></tr>

            # Regex for table rows
            # <tr>\s*<td>(.*?)</td>\s*<td>(\d+)</td>\s*</tr>
            # This is fragile but standard for simple tables.

            # Matches: <tr><td>Card Name</td><td>Points</td></tr>
            # Note: The website might use th, or different attributes.
            # Flexible regex for table cells with potential attributes

            matches = re.findall(r'<tr[^>]*>\s*<td[^>]*>(.*?)</td>\s*<td[^>]*>\s*(\d+)\s*</td>', text, re.DOTALL | re.IGNORECASE)

            if not matches:
                # Fallback: maybe view_text_website saw a text version?
                # The user saw text output.
                # Let's try to parse the text representation if we can get it, but requests.get returns HTML.
                # If regex fails, the table structure might be complex.
                logger.warning("Genesys regex found no matches. Page structure might have changed.")
                # Try finding text directly if it's not in standard tr/td
                return

            # 3. Resolve Cards
            ban_map = {}

            # Ensure DB loaded for search
            await ygo_service.load_card_database()

            for name_raw, points in matches:
                # Clean name (remove HTML entities, etc if needed)
                name = name_raw.strip()
                # Basic cleaning
                name = name.replace('&amp;', '&').replace('&#8217;', "'").replace('’', "'")

                # Search
                card = ygo_service.search_by_name(name)
                if card:
                    ban_map[str(card.id)] = points
                else:
                    logger.warning(f"Genesys: Card not found '{name}'")

            if ban_map:
                # Try to get date from header since we already have response
                date_str = None
                last_modified = response.headers.get("Last-Modified")
                if last_modified:
                     try:
                        dt = email.utils.parsedate_to_datetime(last_modified)
                        date_str = dt.strftime("%Y-%m-%d")
                     except Exception as e:
                        logger.warning(f"Failed to parse Last-Modified header: {e}")

                if not date_str:
                     # specific helper fallback?
                     date_str = await self.get_genesys_effective_date()

                if not date_str:
                     date_str = await self._get_latest_banlist_date("Genesys", ban_map)

                if not date_str:
                     now = datetime.now()
                     date_str = now.strftime("%Y-%m-01")

                await self.save_banlist("Genesys", ban_map, date=date_str)
                logger.info(f"Updated banlist: Genesys ({len(ban_map)} cards) - Date: {date_str}")

        except Exception as e:
            logger.error(f"Error fetching Genesys: {e}")
            self._not_read("Genesys", e)

    async def save_banlist(self, name: str, data: Dict[str, str], date: Optional[str] = None, banlist_type: Optional[str] = None, max_points: int = 100,
                           expected: Any = ANY):
        """
        Saves a banlist (id -> status map) to a JSON file.
        If date is provided, appends it to the filename and includes it in JSON.
        ``expected``: ``revision_of`` the list that is replaced, ``None`` for a new one. ``ChangedMeanwhile`` if it is another by now.
        """
        self._ensure_directory()

        # Infer type if not provided
        if banlist_type is None:
            if "genesys" in name.lower():
                banlist_type = "genesys"
            else:
                banlist_type = "classical"

        filename = name
        if date:
            filename = f"{name}_{date}"

        filepath = os.path.join(BANLIST_DIR, f"{filename}.json")

        content = {
            "name": name,
            "type": banlist_type,
            "cards": data
        }
        if banlist_type == "genesys":
            content["max_points"] = max_points

        if date:
            content["date"] = date

        await io_bound(self._write_json, filepath, content, expected)

    def _write_json(self, filepath, content, expected=ANY):
        with lock_for(filepath):
            before = audit_snapshots.read_json_document(filepath)
            if expected is not ANY and expected != (None if before is None else revision_of(before)):
                raise ChangedMeanwhile()
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(content, f, indent=2)
            name = os.path.splitext(os.path.basename(filepath))[0]
            audit_snapshots.record_document_change(
                "banlist", name, before, content, depth=2,
                summary=f"{'Saved' if before is not None else 'Created'} banlist {name}",
            )

    async def load_banlist(self, name: str) -> Dict:
        """
        Loads the full banlist content (including metadata) from JSON.
        'name' can be the full filename (minus extension) or just the prefix.
        Returns a Dict which always contains "cards".
        """
        filepath = os.path.join(BANLIST_DIR, f"{name}.json")
        if not os.path.exists(filepath):
            return {"cards": {}}

        try:
            content = await io_bound(self._read_json, filepath)
            if "cards" not in content:
                content["cards"] = {}
            return content
        except Exception as e:
            logger.error(f"Error loading banlist {name}: {e}")
            return {"cards": {}}

    def _read_json(self, filepath):
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)

    def get_banlists(self) -> List[str]:
        """Returns a list of available banlist names (filenames without extension)."""
        if not os.path.exists(BANLIST_DIR): return []
        files = [f.replace('.json', '') for f in os.listdir(BANLIST_DIR) if f.endswith('.json')]
        # Sort by Name then Date (descending date usually better? or just alphabetical?)
        # Alphabetical puts Genesys_2024... together.
        return sorted(files, reverse=True) # Reverse ensures newest dates usually come first if format is YYYY-MM-DD

banlist_service = BanlistService()
