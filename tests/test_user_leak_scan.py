"""Multi-user audit: every GET route of the API, asked by a second account, never answers with the first
account's sentinel data. The first account fills as many places as it can; path parameters are filled with its own
names and ids, so that asking for them directly is tried as well."""

import re

from tests.test_user_isolation import SENTINEL_A, _buy, two  # noqa: F401  (fixture)
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

DECK = "Sentinel Admin Deck"
NEVER = "Never Existed Anywhere"


def _fill(admin, owner=None):
    assert admin.post("/api/v1/collections", json={"name": SENTINEL_A}, headers=WEB).status_code == 201
    admin.post(f"/api/v1/collections/{SENTINEL_A}.json/storage", json={"name": "Sentinel Admin Box", "type": "Box"}, headers=WEB)
    admin.post("/api/v1/decks", json={"name": DECK, "main": [1001] * 40, "extra": [], "side": []}, headers=WEB)
    admin.patch("/api/v1/preferences", json={"collection": f"{SENTINEL_A}.json"}, headers=WEB)
    transaction = _buy(admin, SENTINEL_A)
    values = {"filename": f"{SENTINEL_A}.json", "collection": f"{SENTINEL_A}.json", "transaction_id": transaction,
              "name": "Sentinel Admin Box", "deck": DECK, "folder": "main", "card_id": "1",
              "entry_id": transaction, "ref": f"card/1/{SENTINEL_A}"}
    # The first account's own ids, taken from its own lists, to be asked for by the other account.
    found = admin.get("/api/v1/history").json()
    entries = found.get("entries") or found.get("items") or [] if isinstance(found, dict) else found
    if entries:
        values["entry_id"] = str(entries[0].get("id"))
    events = admin.get("/api/v1/history/events").json()
    events = events.get("events") or [] if isinstance(events, dict) else events
    if events:
        values["event_id"] = str(events[0].get("id"))
    orders = admin.get("/api/v1/purchases").json()
    orders = orders.get("orders") or orders.get("purchases") or [] if isinstance(orders, dict) else orders
    if orders:
        values["order_id"] = str(orders[0].get("id") or orders[0].get("order_id"))
    return values


# The administrators' named recovery functions, which hold other accounts' data on purpose (audited): the only answers
# of the normal API that may name another account's things, and only to an administrator.
NAMED_RECOVERY = ("/api/v1/users/backup",  # every account's personal backup
                  "/api/v1/backup/export")  # the whole server, as in the single-user version; written to the history


def test_no_get_route_tells_another_account_the_first_ones_data(two, monkeypatch):  # noqa: F811
    admin, alex, _ = two
    _scan_reads(alex, _fill(admin))


def test_an_administrator_reads_no_other_accounts_data_through_the_normal_routes(two, monkeypatch):  # noqa: F811
    """Being an administrator is no way around the ownership of the normal routes (only the named recovery functions)."""
    admin, alex, alex_id = two
    _scan_reads(admin, _fill(alex, alex_id), allowed=NAMED_RECOVERY)


def _scan_reads(reader, values, allowed=()):
    from src.api.auth import iter_routes

    alex = reader
    app = alex.app
    leaks, asked, skipped = [], 0, []
    for route in iter_routes(app.router.routes):
        path = getattr(route, "path", "")
        if ("GET" not in (getattr(route, "methods", None) or ()) or not path.startswith("/api/v1/")
                or path in allowed):
            continue
        names = re.findall(r"{([^}:]+)(?::[^}]*)?}", path)
        if any(n not in values for n in names):
            skipped.append(path)
            continue
        url = re.sub(r"{([^}:]+)(?::[^}]*)?}", lambda m: values[m.group(1)], path)
        answer = alex.get(url, headers=WEB)
        asked += 1
        if SENTINEL_A in url or DECK in url:
            # Asked by the other's name: the answer must be the same as for a name that never existed (no existence told).
            control = alex.get(url.replace(SENTINEL_A, NEVER).replace(DECK, NEVER), headers=WEB)
            same = (answer.status_code == control.status_code
                    and answer.text.replace(SENTINEL_A, NEVER).replace(DECK, NEVER) == control.text)
            if not same:
                leaks.append(f"{url} -> {answer.status_code} (unknown name: {control.status_code})")
        elif SENTINEL_A in answer.text or DECK in answer.text:
            leaks.append(f"{url} -> {answer.status_code}")
    assert asked > 120, asked  # the scan reached the API
    assert leaks == [], leaks


def _example(schema, spec, values, name="", depth=0):
    """A small valid value for an OpenAPI schema; fields named like a path parameter get the first account's value."""
    if "$ref" in schema:
        schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            choices = [s for s in schema[key] if s.get("type") != "null"] or schema[key]
            return _example(choices[0], spec, values, name, depth)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    if "default" in schema and schema["default"] is not None:
        return schema["default"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        if depth > 4:
            return {}
        required = schema.get("required", [])
        return {k: _example(v, spec, values, k, depth + 1) for k, v in schema.get("properties", {}).items() if k in required}
    if kind == "array":
        return [_example(schema.get("items", {}), spec, values, name, depth + 1)] if schema.get("minItems") else []
    if kind == "integer":
        return max(1, schema.get("minimum", 1))
    if kind == "number":
        return max(1.0, schema.get("minimum", 1.0))
    if kind == "boolean":
        return False
    if name in values:
        return values[name]
    if schema.get("format") == "date":
        return "2026-12-01"
    if schema.get("format") == "date-time":
        return "2026-12-01T00:00:00Z"
    return SENTINEL_A if name in ("name", "collection", "deck", "target", "source") else "x" * max(1, schema.get("minLength", 1))


def _files(root):
    """Every file of the first account (data/ without the other accounts' folders), with its content."""
    found = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_file() and not relative.startswith("users/") and not relative.endswith(".lock"):
            found[relative] = path.read_bytes()
    return found


# What may change in the first account's folder when the other account writes: shared files, each with its reason.
SHARED_WRITES = {
    "users.json": "the account list: the other account's own last sign-in and profile",
    "invitations.json": "not reachable by a user (administrators only); listed in case",
}


# Routes where the first account makes things, and the path parameter their id is asked by.
# Card scans need a picture: their routes are covered in test_user_isolation.
MAKES = {"/api/v1/imports": "import_id", "/api/v1/sealed/products": "product_id", "/api/v1/openings": "opening_id",
         "/api/v1/deck-proposals": "proposal_id"}
BODIES = {"/api/v1/deck-proposals": {"name": DECK + " proposal", "reason": "x", "main": [1001] * 3}}


def _walk(document, wanted, found):
    """Ids under the names of path parameters, anywhere in an answer."""
    if isinstance(document, dict):
        for key, value in document.items():
            if key in wanted and key not in found and isinstance(value, (str, int)) and value != "":
                found[key] = str(value)
            _walk(value, wanted, found)
    elif isinstance(document, list):
        for one in document[:20]:
            _walk(one, wanted, found)


def _make_more(admin, app, spec, values):
    """The first account makes what the scan needs ids of: drafts, openings, products, rooms, a merge, a deleted collection."""
    from src.api.auth import iter_routes

    made = {}
    for path, param in MAKES.items():
        if path == "/api/v1/imports":
            from tests.test_order_times import ARRIVED  # made-up order text of the import tests

            BODIES[path] = {"text": ARRIVED}
        if path == "/api/v1/openings":
            product = values.get("product_id", "x")
            admin.post(f"/api/v1/sealed/products/{product}/stock", json={"quantity": 1, "date": "2026-12-01", "total": "9.00", "language": "EN"},
                       headers=WEB)
            BODIES[path] = {"product_id": product, "date": "2026-12-05", "packs": 2, "cards_per_pack": 2, "set_codes": ["LOB"]}
        body = BODIES.get(path) or _example(spec["paths"][path]["post"].get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {}), spec, values)
        answer = admin.post(path, json=body, headers=WEB)
        made[path] = answer.status_code if answer.status_code < 300 else f"{answer.status_code} {answer.text[:200]} body={body}"
        if answer.status_code < 300:
            document = answer.json()
            found = {}
            _walk(document, {param, "id"}, found)
            if found:
                values[param] = found.get(param) or found["id"]
    for name in ("Sentinel Admin Second", "Sentinel Admin Third"):
        admin.post("/api/v1/collections", json={"name": name}, headers=WEB)
    made["merge"] = admin.post("/api/v1/collections/merge", json={"first": f"{SENTINEL_A}.json", "second": "Sentinel Admin Second.json",
                               "name": "Sentinel Admin Merged"}, headers=WEB).text[:200]
    made["key"] = admin.post("/api/v1/keys", json={"name": "sentinel admin key", "scope": "read"}, headers=WEB).status_code
    made["invitation"] = admin.post("/api/v1/invitations", json={"role": "user"}, headers=WEB).status_code
    devices = admin.get("/api/v1/session/devices", headers=WEB).json()
    found = {}
    _walk(devices, {"id", "session_id"}, found)
    if found:
        values["session_id"] = found.get("session_id") or found["id"]
    made["delete"] = admin.delete("/api/v1/collections/Sentinel Admin Third.json", headers=WEB).status_code
    wanted = set()
    for route in iter_routes(app.router.routes):
        wanted |= set(re.findall(r"{([^}:]+)(?::[^}]*)?}", getattr(route, "path", "")))
    wanted |= {"id"}
    for route in iter_routes(app.router.routes):
        path = getattr(route, "path", "")
        names = re.findall(r"{([^}:]+)(?::[^}]*)?}", path)
        if "GET" in (getattr(route, "methods", None) or ()) and path.startswith("/api/v1/") and all(n in values for n in names):
            answer = admin.get(re.sub(r"{([^}:]+)(?::[^}]*)?}", lambda m: values[m.group(1)], path), headers=WEB)
            if answer.status_code == 200 and "json" in answer.headers.get("content-type", ""):
                found = {}
                _walk(answer.json(), wanted, found)
                for key, value in found.items():
                    values.setdefault(key, value)
                if "id" in found:  # a list's own ids: /api/v1/money/sellers -> seller_id, ...
                    single = path.rstrip("/").rsplit("/", 1)[-1].rstrip("s") + "_id"
                    if single in wanted:
                        values.setdefault(single, found["id"])
    return made


def test_no_write_route_of_another_account_changes_the_first_ones_data(two, monkeypatch, tmp_path):  # noqa: F811
    admin, alex, _ = two
    values = _fill(admin)
    made = _make_more(admin, alex.app, alex.app.openapi(), values)
    print(f"made: {made}")
    admin_keys = admin.get("/api/v1/keys", headers=WEB).json()
    _scan_writes(alex, ("alex", "alex-password"), values, tmp_path / "data")
    assert admin.get("/api/v1/keys", headers=WEB).json() == admin_keys
    still = admin.get("/api/v1/collections")
    assert still.status_code == 200, (still.status_code, still.text[:300])  # the first account is still signed in
    assert SENTINEL_A in still.text, still.text[:500]


def test_an_administrator_changes_no_other_accounts_data_through_the_normal_routes(two, monkeypatch, tmp_path):  # noqa: F811
    """The normal routes act on the administrator's own data too; the server's own routes are left out here (they take
    no account's names, and the named recovery functions have their own tests in test_account_admin.py)."""
    from tests.web_helpers import ACCOUNT

    admin, alex, alex_id = two
    values = _fill(alex, alex_id)
    _make_more(alex, admin.app, admin.app.openapi(), values)
    _scan_writes(admin, (ACCOUNT["username"], ACCOUNT["password"]), values, tmp_path / "data" / "users" / alex_id, personal_only=True)
    assert SENTINEL_A in alex.get("/api/v1/collections").text


def _scan_writes(writer, sign_in, values, root, personal_only=False):
    """``writer`` calls every write route with the names and ids of the account in ``root``; none of its files changes."""
    from src.api.auth import SERVER_ADMIN_ANY_METHOD, iter_routes, server_admin_only

    app = writer.app
    spec = app.openapi()
    before = _files(root)
    asked, skipped, changed = 0, [], {}
    for route in iter_routes(app.router.routes):
        path = getattr(route, "path", "")
        if not path.startswith("/api/v1/") or path == "/api/v1/session/register":
            continue
        for method in sorted((getattr(route, "methods", None) or set()) - {"GET", "HEAD", "OPTIONS"}):
            if (method, path) in (("DELETE", "/api/v1/session"),):
                continue  # signs the writer out; it is its own session
            if personal_only and (server_admin_only(path, method) or any(path.startswith(p) for p in SERVER_ADMIN_ANY_METHOD)):
                continue
            names = re.findall(r"{([^}:]+)(?::[^}]*)?}", path)
            if any(n not in values for n in names):
                skipped.append(f"{method} {path}")
                continue
            url = re.sub(r"{([^}:]+)(?::[^}]*)?}", lambda m: values[m.group(1)], path)
            operation = spec["paths"].get(path, {}).get(method.lower(), {})
            body_schema = operation.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            body = _example(body_schema, spec, values) if body_schema else None
            writer.request(method, url, json=body, headers=WEB)
            asked += 1
            if writer.get("/api/v1/session").json().get("username") != sign_in[0]:  # signed out by the call (password, ...)
                writer.post("/api/v1/session", json={"username": sign_in[0], "password": sign_in[1]}, headers=WEB)
            after = _files(root)
            for name in set(before) | set(after):
                if before.get(name) != after.get(name) and name not in SHARED_WRITES:
                    changed.setdefault(name, f"{method} {url}")
            before = after
    # Left out because no id exists in a test: server administration (catalog edits, updates, ban lists, exchange rates,
    # scan lab: 403 for users, tests/test_users.py), seller separation (a
    # saved order), card scans (a picture) and their pulls.
    print(f"write scan by {sign_in[0]}: {asked} calls, skipped {len(skipped)}: {skipped}")
    assert asked > 120, asked
    assert changed == {}, changed
