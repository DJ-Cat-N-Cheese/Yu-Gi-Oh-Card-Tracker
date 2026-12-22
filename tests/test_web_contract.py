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
    "GET /api/v1/banlists/{name}", "PUT /api/v1/banlists/{name}",
    "GET /api/v1/history", "GET /api/v1/history/{entry_id}", "GET /api/v1/history/{entry_id}/full",
    "POST /api/v1/history/legacy-import",
    "GET /api/v1/images/sync", "POST /api/v1/images/sync", "POST /api/v1/images/sync/cancel",
    "GET /api/v1/purchases", "POST /api/v1/purchases", "GET /api/v1/purchases/summary",
    "GET /api/v1/purchases/cards/{card_id}", "GET /api/v1/purchases/{order_id}",
    "PUT /api/v1/purchases/{order_id}", "DELETE /api/v1/purchases/{order_id}",
    "GET /api/v1/prices/history", "GET /api/v1/prices/latest", "GET /api/v1/db/sets",
    "GET /api/v1/collections/{filename}/changelog",
    "GET /api/v1/scan/status", "POST /api/v1/scan", "POST /api/v1/backup/restore",
}
# These answer with a file, declared with other content types next to FastAPI's empty JSON entry.
FILES = {"GET /api/v1/decks/{filename}/export", "GET /api/v1/images/{filename}"}


@pytest.fixture(scope="module")
def document():
    return json.loads(json.dumps(openapi_document()))


def _operations(document):
    return {f"{method.upper()} {path}": operation for path, item in document["paths"].items()
            for method, operation in item.items()}


def _is_open(schema, document):
    """Whether a schema says nothing about the content: empty, or an object with any keys."""
    if "$ref" in schema:
        schema = document["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    if schema.get("type") == "array":
        return _is_open(schema.get("items", {}), document)
    if schema.get("type") == "object":
        extra = schema.get("additionalProperties")
        return not schema.get("properties") and not (isinstance(extra, dict) and extra)
    return not any(key in schema for key in ("type", "anyOf", "oneOf", "allOf", "enum", "const"))


def _untyped(document):
    found = set()
    for name, operation in _operations(document).items():
        answers = [response["content"][JSON].get("schema", {}) for status, response in operation["responses"].items()
                   if status.startswith("2") and JSON in response.get("content", {})]
        if any(_is_open(schema, document) for schema in answers):
            found.add(name)
    return found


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
