"""The contract between server and web app: the committed schema, typed answers, one error shape."""

import json
import re
from pathlib import Path

import pytest

from src import cli
from src.web.app import openapi_document

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
JSON = "application/json"

# Routes whose answer the schema does not describe. Older than the web app; a new route never
# joins this list, and a route the web app calls has to leave it.
UNTYPED = {
    "GET /api/v1/db/overlay", "PUT /api/v1/db/overlay", "GET /api/v1/db/overlay/summary",
    "GET /api/v1/db/overlay/migration", "POST /api/v1/db/overlay/migration",
    "GET /api/v1/db/overlay/migration/report", "POST /api/v1/db/overlay/migration/possible-deletions",
    "GET /api/v1/db/update", "GET /api/v1/db/update/items", "POST /api/v1/db/update/check",
    "POST /api/v1/db/update/apply", "POST /api/v1/db/update/undo",
    "GET /api/v1/db/duplicates", "POST /api/v1/db/duplicates/merge", "POST /api/v1/db/duplicates/undo",
    "POST /api/v1/history/legacy-import",
    "GET /api/v1/images/sync", "POST /api/v1/images/sync", "POST /api/v1/images/sync/cancel",
    "GET /api/v1/purchases", "POST /api/v1/purchases", "GET /api/v1/purchases/summary",
    "GET /api/v1/purchases/cards/{card_id}", "GET /api/v1/purchases/{order_id}",
    "PUT /api/v1/purchases/{order_id}", "DELETE /api/v1/purchases/{order_id}",
    "GET /api/v1/db/sets",
    "GET /api/v1/collections/{filename}/changelog",
    "GET /api/v1/scan/status", "POST /api/v1/scan", "POST /api/v1/backup/restore",
}
# These answer with a file, declared with other content types next to FastAPI's empty JSON entry.
FILES = {"GET /api/v1/decks/{filename}/export", "GET /api/v1/images/{filename}", "GET /api/v1/recovery/{name}/file"}


# Parts of typed answers that the schema leaves open. A page must not build on them; describe them first.
OPEN_PARTS = {
    # Before and after are what the changed record looks like; every kind of record has its own.
    "GET /api/v1/history": {".items[].before", ".items[].after", ".items[].metadata"},
    "GET /api/v1/history/{entry_id}": {".before", ".after", ".metadata"},
    "GET /api/v1/history/{entry_id}/full": {".before", ".after"},
    "GET /api/v1/db/sets/{set_code}": {".cards[]", ".set"},
    "GET /api/v1/history/status": {".storage"},
    "GET /api/v1/live/poll": {".events[].data"},  # a part of it per topic: web/src/data/live.ts
    "GET /api/v1/preferences": {".choices"},  # each page checks its own: web/src/data/choice.ts
    "PATCH /api/v1/preferences": {".choices"},
    "GET /api/v1/prices/history": {"[].points[].x"},
    "GET /api/v1/prices/latest": {"[].point.x"},
    "GET /api/v1/updates": {".jobs[].result"},
    "PATCH /api/v1/updates": {".jobs[].result"},
    "POST /api/v1/prices/points": {".rejected[]"},
    "POST /api/v1/prices/points/batch": {".rejected[]"},
}


@pytest.fixture(scope="module")
def document():
    return json.loads(json.dumps(openapi_document()))


def _operations(document):
    return {f"{method.upper()} {path}": operation for path, item in document["paths"].items()
            for method, operation in item.items()}


def _open_parts(schema, document, path="", above=()):
    """Where a schema says nothing about the content: empty, or an object with any keys. Every level counts."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        if name not in above:  # a tree refers to itself
            yield from _open_parts(document["components"]["schemas"][name], document, path, (*above, name))
        return
    branches = [branch for key in ("anyOf", "oneOf", "allOf") for branch in schema.get(key, [])]
    for branch in branches:
        yield from _open_parts(branch, document, path, above)
    if schema.get("type") == "array":
        yield from _open_parts(schema.get("items", {}), document, f"{path}[]", above)
    elif schema.get("type") == "object":
        extra = schema.get("additionalProperties")
        for name, part in schema.get("properties", {}).items():
            yield from _open_parts(part, document, f"{path}.{name}", above)
        if isinstance(extra, dict) and extra:
            yield from _open_parts(extra, document, f"{path}.*", above)
        elif not schema.get("properties"):
            yield path
    elif not branches and not any(key in schema for key in ("type", "enum", "const")):
        yield path


def _open_answers(document):
    """Route -> the parts of its answer that are open; "" is the whole answer."""
    found = {}
    for name, operation in _operations(document).items():
        answers = [response["content"][JSON].get("schema", {}) for status, response in operation["responses"].items()
                   if status.startswith("2") and JSON in response.get("content", {})]
        parts = {part for schema in answers for part in _open_parts(schema, document)}
        if parts:
            found[name] = parts
    return found


def _untyped(document):
    return {name for name, parts in _open_answers(document).items() if "" in parts or "[]" in parts}


def test_the_committed_schema_is_current(document):
    committed = json.loads((WEB / "openapi.json").read_text(encoding="utf-8"))
    assert committed == document, ("The API changed. Run `python -m src.cli openapi > web/openapi.json` and "
                                   "`npm run api` in web/, and commit both files.")


def test_the_command_prints_the_same_schema(document, capsys):
    assert cli.main(["openapi"]) == 0
    assert json.loads(capsys.readouterr().out) == document


def test_new_routes_describe_their_answer(document):
    untyped = _untyped(document) - FILES
    assert untyped - UNTYPED == set(), "Give these routes a response model"
    assert UNTYPED - untyped == set(), "These routes are typed now: remove them from UNTYPED"


def test_the_open_parts_inside_typed_answers_are_known(document):
    # ``ItemRef.info`` of the ledger is open on purpose: each game names other things, and only people read it.
    known = {name: {part for part in parts if not part.endswith("item.info")}
             for name, parts in _open_answers(document).items() if name not in UNTYPED | FILES}
    found = {name: parts for name, parts in known.items() if parts}
    assert found == OPEN_PARTS, "Describe new parts; remove from OPEN_PARTS what is described now"


def _routes_used_by_the_web_app():
    call = re.compile(r"\.(GET|POST|PUT|PATCH|DELETE)\(\s*[\"'`](/api/[^\"'`]+)")
    for file in sorted((WEB / "src").rglob("*.ts*")):
        if not file.name.endswith(".d.ts"):
            for method, path in call.findall(file.read_text(encoding="utf-8")):
                yield f"{method} {path}"


def test_every_route_the_web_app_uses_is_typed(document):
    used = set(_routes_used_by_the_web_app())
    assert "POST /api/v1/session" in used  # the search above still finds the calls
    assert used <= set(_operations(document))
    assert used & (_untyped(document) | UNTYPED) == set(), "Give these routes a response model"


def test_every_route_declares_the_one_error_shape(document):
    reference = {"$ref": "#/components/schemas/ErrorResponse"}
    for name, operation in _operations(document).items():
        for status in ("4XX", "5XX"):
            assert operation["responses"][status]["content"][JSON]["schema"] == reference, name
        assert "422" not in operation["responses"], name
    assert set(document["components"]["schemas"]["ErrorResponse"]["required"]) == {"detail", "code"}
