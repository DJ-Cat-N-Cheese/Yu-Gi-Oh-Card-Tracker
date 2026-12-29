import json
import logging
import re
import stat
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main

from starlette.websockets import WebSocketDisconnect

from src import cli
from src.api import auth_routes, common
from src.api.auth import iter_routes
from src.core.actor_context import (
    DEFAULT_ACTOR,
    Actor,
    acting_as,
    get_current_actor,
    reset_current_actor,
    set_current_actor,
)
from src.core.models import Collection
from src.core.persistence import PersistenceManager
from src.services import auth_middleware
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter, scope_allows
from src.services.auth_service import auth_service
from src.web import session_cookie, sessions
from src.web.sessions import SessionStore
from src.services import users


# --------------------------------------------------------------------------- service


@pytest.fixture
def service(tmp_path):
    return ApiKeyService(tmp_path / 'api_keys.json')


def test_created_key_is_never_stored_and_file_is_private(service):
    created = service.create_key('agent', 'write')

    assert created.key.startswith(f'oyk_{created.record.id}_')
    raw = service.path.read_text(encoding='utf-8')
    assert created.key not in raw
    assert created.key.split('_', 2)[2] not in raw
    payload = json.loads(raw)
    assert payload['schema_version'] == 1
    stored = payload['keys'][0]
    assert stored['hash'] != created.key and len(stored['salt']) == 32
    assert stat.S_IMODE(service.path.stat().st_mode) == 0o600
    assert 'key' not in created.record.public_dict()
    assert 'hash' not in created.record.public_dict() and 'salt' not in created.record.public_dict()
    assert created.key not in repr(created)


def test_same_key_material_gets_distinct_salted_hashes(service):
    first = service.create_key('a', 'read').record
    second = service.create_key('b', 'read').record
    assert first.salt != second.salt and first.hash != second.hash


def test_verify_accepts_valid_and_rejects_tampered_unknown_revoked_and_expired(service):
    created = service.create_key('agent', 'read')
    key = created.key

    assert service.verify(key).id == created.record.id
    assert service.verify(key[:-1] + ('A' if key[-1] != 'A' else 'B')) is None
    assert service.verify('oyk_deadbeef_whatever') is None
    assert service.verify('not-a-key') is None
    assert service.verify('') is None

    service.revoke_key(created.record.id)
    assert service.verify(key) is None
    assert service.get_key(created.record.id).status == 'revoked'

    expiring = service.create_key('temp', 'read', expires_in_days=1)
    assert service.verify(expiring.key) is not None
    expiring.record.expires_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    assert service.verify(expiring.key) is None
    assert expiring.record.status == 'expired'


def test_verify_records_last_used(service):
    created = service.create_key('agent', 'read')
    assert created.record.last_used_at is None
    service.verify(created.key)
    reloaded = ApiKeyService(service.path).get_key(created.record.id)
    assert reloaded.last_used_at is not None


def test_revocation_from_another_process_is_picked_up(service):
    created = service.create_key('agent', 'admin')
    assert service.verify(created.key) is not None

    ApiKeyService(service.path).revoke_key(created.record.id)  # e.g. the CLI

    assert service.verify(created.key) is None


@pytest.mark.parametrize(
    ('name', 'scope', 'days', 'message'),
    [
        ('', 'read', None, 'name is required'),
        ('x' * 65, 'read', None, '64 characters'),
        ('bad\nname', 'read', None, 'control characters'),
        ('ok', 'root', None, 'Scope must be one of'),
        ('ok', 'read', 0, 'between 1 and 3650 days'),
        ('ok', 'read', 3651, 'between 1 and 3650 days'),
        ('ok', 'read', 99999999, 'between 1 and 3650 days'),
    ],
)
def test_create_validation(service, name, scope, days, message):
    with pytest.raises(ValueError, match=message):
        service.create_key(name, scope, days)


def test_scope_hierarchy():
    assert scope_allows('admin', 'write') and scope_allows('admin', 'read')
    assert scope_allows('write', 'read') and not scope_allows('write', 'admin')
    assert not scope_allows('read', 'write')
    assert not scope_allows('bogus', 'read')


def test_corrupt_key_file_fails_closed_and_is_never_overwritten(service):
    from src.services.api_key_service import ApiKeyStoreUnavailable

    created = service.create_key('agent', 'admin')
    service.path.write_text('{not json', encoding='utf-8')
    assert service.verify(created.key) is None
    assert not service.store_available
    with pytest.raises(ApiKeyStoreUnavailable, match='unreadable'):
        service.create_key('another', 'read')
    with pytest.raises(ApiKeyStoreUnavailable):
        service.revoke_key(created.record.id)
    assert service.path.read_text(encoding='utf-8') == '{not json'
    assert cli.main(['api-key', 'create', '--name', 'x', '--scope', 'read'], service) == 1
    assert cli.main(['api-key', 'revoke', created.record.id], service) == 1


def test_key_file_writes_are_fsynced_and_file_locked(service, monkeypatch):
    import src.services.api_key_service as module

    synced, locks = [], []
    real_fsync, real_flock = module.os.fsync, module.fcntl.flock
    monkeypatch.setattr(module.os, 'fsync', lambda fd: (synced.append(fd), real_fsync(fd)))
    monkeypatch.setattr(module.fcntl, 'flock', lambda handle, op: (locks.append(op), real_flock(handle, op)))

    created = service.create_key('agent', 'read')
    assert synced and module.fcntl.LOCK_EX in locks
    synced.clear()
    service.revoke_key(created.record.id)
    assert synced


def test_last_used_update_does_not_undo_a_concurrent_revoke(service):
    created = service.create_key('agent', 'read')
    other_process = ApiKeyService(service.path)
    record = service.get_key(created.record.id)
    other_process.revoke_key(created.record.id)
    service._touch(record)  # stale in-memory record from before the revoke
    assert ApiKeyService(service.path).get_key(created.record.id).status == 'revoked'


def test_failed_attempt_limiter_blocks_and_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr('src.services.api_key_service.time.monotonic', lambda: now[0])
    limiter = FailedAttemptLimiter(max_failures=3, window_seconds=60)

    for _ in range(3):
        assert limiter.retry_after('1.2.3.4') == 0
        limiter.record_failure('1.2.3.4')
    assert limiter.retry_after('1.2.3.4') > 0
    assert limiter.retry_after('5.6.7.8') == 0

    now[0] += 61
    assert limiter.retry_after('1.2.3.4') == 0


# --------------------------------------------------------------------------- actor context


def test_actor_context_defaults_and_restores():
    assert get_current_actor() == DEFAULT_ACTOR == Actor(kind='user', name='local-user', source='ui')
    actor = Actor(kind='api_key', name='agent', key_id='abc', source='mcp')
    token = set_current_actor(actor)
    assert get_current_actor() is actor
    reset_current_actor(token)
    assert get_current_actor() == DEFAULT_ACTOR
    with acting_as(Actor(kind='system', name='importer', source='import')) as current:
        assert get_current_actor() is current
    assert get_current_actor() == DEFAULT_ACTOR


# --------------------------------------------------------------------------- HTTP (main.app)


@pytest.fixture
def api(tmp_path, monkeypatch):
    """main.app with isolated key store, collections and limiter."""
    key_service = ApiKeyService(tmp_path / 'api_keys.json')
    monkeypatch.setattr(auth_middleware, 'api_key_service', key_service)
    monkeypatch.setattr(auth_routes, 'api_key_service', key_service)
    monkeypatch.setattr(auth_middleware, 'api_key_auth_limiter', FailedAttemptLimiter(max_failures=5))

    collections_dir = tmp_path / 'collections'
    collections_dir.mkdir()
    test_persistence = PersistenceManager(data_dir=str(collections_dir), decks_dir=str(tmp_path / 'decks'))
    monkeypatch.setattr(common, "persistence", test_persistence)
    test_persistence.save_collection(Collection(name='Main'), 'main.json')

    seen_actors = []
    original_list_collections = test_persistence.list_collections

    def list_collections():
        seen_actors.append(get_current_actor())
        return original_list_collections()

    monkeypatch.setattr(test_persistence, 'list_collections', list_collections)

    client = TestClient(main.app, follow_redirects=False)
    keys = {scope: key_service.create_key(f'{scope}-key', scope).key for scope in ('read', 'write', 'admin')}
    yield SimpleNamespace(client=client, keys=keys, service=key_service, seen_actors=seen_actors)
    client.close()


def bearer(key, **extra):
    return {'Authorization': f'Bearer {key}', **extra}


def test_read_key_can_get_but_not_mutate(api):
    headers = bearer(api.keys['read'])
    assert api.client.get('/api/v1/collections', headers=headers).status_code == 200
    assert api.client.get('/api/v1/collections/main.json', headers=headers).status_code == 200

    for method, path, body in (
        ('POST', '/api/v1/collections', {'name': 'New'}),
        ('PATCH', '/api/v1/collections/main.json/cards/1', {'quantity': 1, 'set_code': 'X', 'rarity': 'Common'}),
        ('DELETE', '/api/v1/collections/main.json', None),
    ):
        response = api.client.request(method, path, headers=headers, json=body)
        assert response.status_code == 403, (method, path)
        assert response.json() == {'detail': "Insufficient scope: requires 'write'", 'code': 'forbidden'}


def test_write_key_can_mutate_collections_but_not_admin_routes(api):
    headers = bearer(api.keys['write'])
    response = api.client.post('/api/v1/collections', headers=headers, json={'name': 'New'})
    assert response.status_code == 201

    for method, path, body in (
        ('DELETE', '/api/v1/collections/New.json', None),  # D3: whole-collection deletion is admin
        ('POST', '/api/v1/db/import/card', {'url': 'https://yugipedia.com/wiki/X'}),
        ('POST', '/api/v1/db/import/set', {'url': 'https://yugipedia.com/wiki/X'}),
        # Multi-user: /api/v1/keys is every account's own list now; escalation is tested below.
        # Catalog administration (routes_catalog, registered in AREA_ROUTERS)
        ('PUT', '/api/v1/db/overlay', {'schema_version': 1, 'languages': {}}),
        ('POST', '/api/v1/db/refresh', {}),
        ('PATCH', '/api/v1/db/cards/1', {'desc': 'x'}),
        ('DELETE', '/api/v1/db/cards/1', None),
        ('POST', '/api/v1/db/cards/1/variants', {'set_code': 'A-1', 'set_rarity': 'Common'}),
        ('POST', '/api/v1/db/sets/LOB/rename', {'new_prefix': 'LOB2'}),
        ('DELETE', '/api/v1/db/sets/LOB', None),
        ('PUT', '/api/v1/banlists/x', {'cards': {}}),
        ('POST', '/api/v1/banlists/refresh', None),
        ('POST', '/api/v1/db/overlay/migration', None),
        ('POST', '/api/v1/db/overlay/migration/possible-deletions', {'action': 'apply'}),
        ('GET', '/api/v1/db/overlay/migration/report', None),
        ('DELETE', '/api/v1/db/cards/1/edits', None),
    ):
        response = api.client.request(method, path, headers=headers, json=body)
        assert response.status_code == 403, (method, path)
        assert response.json() == {'detail': "Insufficient scope: requires 'admin'", 'code': 'forbidden'}


def test_a_write_key_manages_only_its_accounts_keys_and_cannot_make_a_stronger_one(api):
    headers = bearer(api.keys['write'])
    escalate = api.client.post('/api/v1/keys', headers=headers, json={'name': 'escalate', 'scope': 'admin'})
    assert escalate.status_code == 403 and "cannot get more than 'write'" in escalate.json()['detail']
    created = api.client.post('/api/v1/keys', headers=headers, json={'name': 'mine', 'scope': 'read'})
    assert created.status_code == 201
    other = users.user_store.create('other', 'other-password', role='user')
    theirs = api.service.create_key('theirs', 'read', user_id=other.id)
    listed = {item['name'] for item in api.client.get('/api/v1/keys', headers=headers).json()}
    assert 'mine' in listed and 'theirs' not in listed  # only the own account's keys
    assert api.client.delete(f'/api/v1/keys/{theirs.record.id}', headers=headers).status_code == 404
    assert api.service.get_key(theirs.record.id).status == 'active'


def test_admin_key_manages_keys_and_new_key_value_is_returned_once(api):
    headers = bearer(api.keys['admin'])
    api.client.post('/api/v1/collections', headers=headers, json={'name': 'Temp'})
    assert api.client.delete('/api/v1/collections/Temp.json', headers=headers).status_code == 200
    listing = api.client.get('/api/v1/keys', headers=headers)
    assert listing.status_code == 200
    assert {item['scope'] for item in listing.json()} == {'read', 'write', 'admin'}
    assert all('key' not in item and 'hash' not in item for item in listing.json())

    created = api.client.post('/api/v1/keys', headers=headers, json={'name': 'cli', 'scope': 'read'})
    assert created.status_code == 201
    new_key = created.json()['key']
    assert api.client.get('/api/v1/collections', headers=bearer(new_key)).status_code == 200
    assert new_key not in api.client.get('/api/v1/keys', headers=headers).text

    revoked = api.client.delete(f"/api/v1/keys/{created.json()['id']}", headers=headers)
    assert revoked.status_code == 200 and revoked.json()['status'] == 'revoked'
    assert api.client.get('/api/v1/collections', headers=bearer(new_key)).status_code == 401
    assert api.client.delete('/api/v1/keys/nope', headers=headers).status_code == 404


def test_revoked_expired_and_invalid_keys_get_401(api):
    record = api.service.verify(api.keys['read'])
    api.service.revoke_key(record.id)
    expiring = api.service.create_key('expiring', 'admin', expires_in_days=1)
    expiring.record.expires_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()

    for key in (api.keys['read'], expiring.key, 'oyk_00000000_bogus', 'garbage'):
        response = api.client.get('/api/v1/collections', headers=bearer(key))
        assert response.status_code == 401
        assert response.json() == {'detail': 'Invalid API key', 'code': 'invalid_api_key'}
        assert response.headers['www-authenticate'].startswith('Bearer')


def test_repeated_failed_key_auth_is_rate_limited_but_valid_keys_still_work(api):
    for _ in range(5):
        assert api.client.get('/api/v1/collections', headers=bearer('oyk_x_bad')).status_code == 401
    blocked = api.client.get('/api/v1/collections', headers=bearer('oyk_x_bad'))
    assert blocked.status_code == 429
    assert blocked.json() == {'detail': 'Too many failed authentication attempts',
                              'code': 'too_many_requests'}
    assert int(blocked.headers['retry-after']) > 0
    # D1: a valid key from the throttled address is never locked out.
    assert api.client.get('/api/v1/collections', headers=bearer(api.keys['read'])).status_code == 200


def test_unreadable_key_store_returns_503_without_counting_failures(api):
    api.service.path.write_text('{not json', encoding='utf-8')
    for _ in range(7):
        response = api.client.get('/api/v1/collections', headers=bearer(api.keys['read']))
        assert response.status_code == 503
        assert response.json() == {'detail': 'API key store unavailable', 'code': 'unavailable'}
    assert auth_middleware.api_key_auth_limiter.retry_after('testclient') == 0


def test_missing_credentials_unchanged(api):
    response = api.client.get('/api/v1/collections')
    assert response.status_code == 401
    assert response.json() == {'detail': 'Not authenticated', 'code': 'not_authenticated'}
    response = api.client.get('/api/v1/collections', headers={'Authorization': 'Basic Zm9vOmJhcg=='})
    assert response.status_code == 401


def test_api_docs_require_auth_and_list_routes_with_bearer_scheme(api):
    assert api.client.get('/api/docs').status_code == 401
    assert api.client.get('/api/openapi.json').status_code == 401

    docs = api.client.get('/api/docs', headers=bearer(api.keys['read']))
    assert docs.status_code == 200 and '/api/v1/collections/{filename}' in docs.text
    assert '<script' not in docs.text  # nothing loaded from other sites
    schema = api.client.get('/api/openapi.json', headers=bearer(api.keys['read'])).json()
    assert '/api/v1/collections' in schema['paths'] and '/api/v1/keys' in schema['paths']
    assert any(scheme['type'] == 'http' for scheme in schema['components']['securitySchemes'].values())


def test_actor_context_for_api_key_requests(api):
    me = api.client.get('/api/v1/auth/me', headers=bearer(api.keys['write']))
    assert me.status_code == 200
    record = api.service.verify(api.keys['write'])
    assert me.json() == {'kind': 'api_key', 'name': 'write-key', 'scope': 'write', 'key_id': record.id, 'source': 'api'}

    me = api.client.get('/api/v1/auth/me', headers=bearer(api.keys['write'], **{'X-OpenYuGi-Source': 'mcp'}))
    assert me.json()['source'] == 'mcp'

    # Services called through the route's io-bound helper (a worker thread) see the actor too.
    api.client.get('/api/v1/collections', headers=bearer(api.keys['read'], **{'X-OpenYuGi-Source': 'MCP'}))
    assert api.seen_actors[-1] == Actor(kind='api_key', name='read-key', key_id=api.service.verify(api.keys['read']).id, source='mcp',
                                        user_id=users.owner_of_old_keys(users.user_store))
    assert get_current_actor() == DEFAULT_ACTOR  # reset after the request


@pytest.fixture
def session(api, monkeypatch, tmp_path):
    """The client also holds the cookie of a signed-in browser."""
    store = SessionStore(tmp_path / 'sessions.json')
    monkeypatch.setattr(sessions, 'session_store', store)
    api.client.cookies.set(session_cookie.COOKIE_NAME, store.create('Test browser', users.owner_of_old_keys(users.user_store)))
    return store


def test_session_has_admin_scope_and_the_user_as_actor(api, session):
    username = auth_service.config_manager.get_auth_username()
    web = {'X-OpenYuGi-Client': 'web'}
    assert api.client.get('/api/v1/collections').status_code == 200
    assert api.seen_actors[-1] == Actor(kind='user', name=username, source='api', user_id=users.owner_of_old_keys(users.user_store))
    assert api.client.post('/api/v1/collections', json={'name': 'Session'}, headers=web).status_code == 201
    assert api.client.get('/api/v1/keys').status_code == 200
    me = api.client.get('/api/v1/auth/me', headers=web).json()
    assert me == {'kind': 'user', 'name': username, 'scope': 'admin', 'key_id': None, 'source': 'ui'}
    assert api.client.get('/api/docs').status_code == 200


def test_explicit_bearer_takes_precedence_over_session(api, session):
    response = api.client.post('/api/v1/collections', headers=bearer(api.keys['read']), json={'name': 'X'})
    assert response.status_code == 403
    assert api.client.get('/api/v1/collections', headers=bearer('oyk_x_bad')).status_code == 401


def test_key_values_never_logged(api, caplog):
    with caplog.at_level(logging.DEBUG):
        created = api.client.post('/api/v1/keys', headers=bearer(api.keys['admin']), json={'name': 'logged?', 'scope': 'read'})
        new_key = created.json()['key']
        api.client.get('/api/v1/collections', headers=bearer(new_key))
        api.client.get('/api/v1/collections', headers=bearer(new_key + 'x'))
    for key in (*api.keys.values(), new_key):
        assert key not in caplog.text
        assert key.split('_', 2)[2] not in caplog.text


# --------------------------------------------------------------------------- CLI


def test_cli_create_list_revoke(service, capsys):
    assert cli.main(['api-key', 'create', '--name', 'headless', '--scope', 'write', '--expires-days', '30'], service) == 0
    out, err = capsys.readouterr()
    key = out.strip()
    assert key.startswith('oyk_') and key not in err
    record = service.verify(key)
    assert record.scope == 'write' and record.expires_at

    assert cli.main(['api-key', 'list'], service) == 0
    out, _ = capsys.readouterr()
    assert record.id in out and 'headless' in out and key not in out and record.hash not in out

    assert cli.main(['api-key', 'revoke', record.id], service) == 0
    assert service.verify(key) is None
    assert cli.main(['api-key', 'revoke', 'missing'], service) == 1
    assert cli.main(['api-key', 'create', '--name', ' ', '--scope', 'read'], service) == 2
    with pytest.raises(SystemExit):
        cli.main(['api-key', 'create', '--name', 'x', '--scope', 'root'], service)


def test_admin_key_catalog_import_sees_key_actor_in_service_worker_thread(api, monkeypatch):
    from src.services import updates
    from src.services.ygo_api import ygo_service
    from src.services.yugipedia_service import yugipedia_service

    seen = []

    async def get_card_details(url):
        return {'name': 'Test', 'type': 'Normal Spell', 'desc': 'A test.', 'sets': []}

    async def import_from_yugipedia(card_data, sets, language='en'):
        seen.append(await ygo_service._run_off_loop(get_current_actor))
        return True, 'Imported'

    async def load_card_database(language='en', *_, **__):
        return []

    # Without this the real card database is downloaded, and every later test finds it in memory and in the shared folder.
    monkeypatch.setattr(ygo_service, 'load_card_database', load_card_database)
    monkeypatch.setattr(yugipedia_service, 'get_card_details', get_card_details)
    monkeypatch.setattr(ygo_service, 'import_from_yugipedia', import_from_yugipedia)

    async def just_do(language, summary, work):  # what makes it undoable needs a card database
        return await work(), None

    monkeypatch.setattr(updates.catalog_updates.edits, 'change', just_do)

    response = api.client.post(
        '/api/v1/db/import/card', headers=bearer(api.keys['admin']), json={'url': 'https://yugipedia.com/wiki/Test'}
    )
    assert response.status_code == 200
    record = api.service.verify(api.keys['admin'])
    assert seen == [Actor(kind='api_key', name='admin-key', key_id=record.id, source='api', user_id=users.owner_of_old_keys(users.user_store))]


# --------------------------------------------------------------------------- fail-closed scope guards (R1-01)


def test_every_registered_api_route_declares_a_scope():
    from src.api.auth import iter_routes, unscoped_api_routes

    api_paths = {route.path for route in iter_routes(main.app.router.routes) if route.path.startswith('/api/')}
    assert {'/api/v1/collections', '/api/v1/keys', '/api/docs', '/api/openapi.json'} <= api_paths
    assert {'/api/v1/db/overlay', '/api/v1/db/overlay/migration', '/api/v1/db/cards/{card_id}/variants'} <= api_paths
    assert unscoped_api_routes(main.app) == []


def _app_with_unguarded_router():
    from fastapi import APIRouter, Depends, FastAPI

    from src.api.auth import require_scope

    unguarded = APIRouter(prefix='/api/v1')

    @unguarded.post('/purchases')
    async def add_purchase():
        return {'ok': True}

    @unguarded.get('/purchases')
    async def list_purchases():
        return []

    guarded = APIRouter(prefix='/api/v1', dependencies=[Depends(require_scope('admin'))])

    @guarded.post('/admin-thing')
    async def admin_thing():
        return {'ok': True}

    test_app = FastAPI()
    test_app.include_router(unguarded)
    test_app.include_router(guarded)
    test_app.add_middleware(auth_middleware.AuthenticationMiddleware)
    return test_app


def test_scope_guard_audit_reports_unguarded_router():
    from src.api.auth import unscoped_api_routes

    assert unscoped_api_routes(_app_with_unguarded_router()) == ['POST /api/v1/purchases', 'GET /api/v1/purchases']


def test_read_key_cannot_mutate_through_a_router_without_declared_scope(api):
    client = TestClient(_app_with_unguarded_router())
    try:
        response = client.post('/api/v1/purchases', headers=bearer(api.keys['read']))
        assert response.status_code == 403
        assert response.json() == {'detail': "Insufficient scope: requires 'write'", 'code': 'forbidden'}
        assert client.get('/api/v1/purchases', headers=bearer(api.keys['read'])).status_code == 200
        assert client.post('/api/v1/purchases', headers=bearer(api.keys['write'])).status_code == 200
        assert client.post('/api/v1/admin-thing', headers=bearer(api.keys['write'])).status_code == 403
    finally:
        client.close()


# --------------------------------------------------------------------------- Settings helpers (R1-05, R1-06)


def test_scope_guard_audit_reports_mounted_apps_and_raw_routes():
    from fastapi import FastAPI
    from starlette.responses import PlainTextResponse
    from starlette.routing import Mount, Route, WebSocketRoute

    from src.api.auth import SCOPE_MARKER, unscoped_api_routes

    async def raw(request):
        return PlainTextResponse('raw')

    async def ws(websocket):
        await websocket.close()

    sub_app = FastAPI()

    @sub_app.post('/tool')
    async def tool():
        return {}

    scoped_sub_app = FastAPI()
    setattr(scoped_sub_app, SCOPE_MARKER, 'admin')  # declares it enforces scopes itself

    test_app = _app_with_unguarded_router()
    test_app.router.routes.extend([
        Route('/api/v1/raw', raw),
        WebSocketRoute('/api/v1/socket', ws),
        Mount('/api/mcp', app=sub_app),
        Mount('/api/scoped', app=scoped_sub_app),
        Mount('/static', routes=[Route('/api/not-api', raw)]),
        Mount('', routes=[Route('/api/v1/nested-raw', raw)]),
    ])

    missing = unscoped_api_routes(test_app)
    assert 'ROUTE /api/v1/raw' in missing
    assert 'WEBSOCKET /api/v1/socket' in missing
    assert 'MOUNT /api/mcp' in missing
    assert 'ROUTE /api/v1/nested-raw' in missing
    assert not any('/api/scoped' in item or 'not-api' in item for item in missing)
    assert unscoped_api_routes(main.app) == []


# --------------------------------------------------------------------------- history (#569)


@pytest.fixture
def key_history(tmp_path):
    from src.core.audit import audit

    audit.set_directory(str(tmp_path / 'audit'))
    yield audit
    audit.set_directory(None)


def _key_entries(audit_log):
    return [e for e in audit_log.iter_entries(newest_first=False) if e['entity_type'] == 'api_key']


def _assert_no_secret_material(audit_log, *secrets_):
    raw = ''.join(p.read_text() for p in Path(audit_log.directory).glob('*.jsonl'))
    for secret in secrets_:
        assert secret not in raw


def test_ui_key_create_and_revoke_are_in_the_history(service, key_history):
    """Settings page path: the service is called from a UI handler (default actor)."""
    created = service.create_key('laptop', 'write')
    service.revoke_key(created.record.id)
    service.revoke_key(created.record.id)  # already revoked: no second entry
    create, revoke = _key_entries(key_history)
    assert (create['action'], revoke['action']) == ('create', 'revoke')
    assert create['entity_id'] == created.record.id and create['source'] == 'ui'
    assert create['after']['name'] == 'laptop' and create['after']['scope'] == 'write'
    assert revoke['before']['status'] == 'active' and revoke['after']['status'] == 'revoked'
    assert set(create['after']) == set(created.record.public_dict())
    _assert_no_secret_material(key_history, created.key, created.record.hash, created.record.salt)


def test_cli_key_create_and_revoke_are_in_the_history(service, key_history, capsys):
    assert cli.main(['api-key', 'create', '--name', 'headless', '--scope', 'read'], service=service) == 0
    key_id = service.list_keys()[0].id
    assert cli.main(['api-key', 'revoke', key_id], service=service) == 0
    entries = _key_entries(key_history)
    assert [e['action'] for e in entries] == ['create', 'revoke']
    assert all(e['source'] == 'system' and e['actor']['kind'] == 'user' for e in entries)
    printed_key = next(word for word in capsys.readouterr().out.split() if word.startswith('oyk_'))
    record = service.get_key(key_id)
    _assert_no_secret_material(key_history, printed_key, record.hash, record.salt)


def test_api_key_create_and_revoke_are_in_the_history_with_the_admin_key_actor(api, key_history):
    headers = bearer(api.keys['admin'])
    admin_id = api.service.parse_key_id(api.keys['admin'])
    created = api.client.post('/api/v1/keys', headers=headers, json={'name': 'agent', 'scope': 'read'})
    assert created.status_code == 201
    assert api.client.delete(f"/api/v1/keys/{created.json()['id']}", headers=headers).status_code == 200
    entries = _key_entries(key_history)
    assert [e['action'] for e in entries] == ['create', 'revoke']
    for entry in entries:
        assert entry['actor'] == {'kind': 'api_key', 'name': 'admin-key', 'key_id': admin_id}
        assert entry['source'] == 'api'
    record = api.service.get_key(created.json()['id'])
    _assert_no_secret_material(key_history, created.json()['key'], record.hash, record.salt)

    # History is readable with a read key (D2) and not without credentials.
    listing = api.client.get('/api/v1/history', headers=bearer(api.keys['read']),
                             params={'entity_type': 'api_key'})
    assert listing.status_code == 200 and listing.json()['total'] == 2
    assert api.client.get('/api/v1/history/status', headers=bearer(api.keys['read'])).status_code == 200
    assert api.client.get('/api/v1/history').status_code == 401


SUGGEST_MAY = {
    'GET /api/openapi.json', 'GET /api/v1/auth/me', 'GET /api/v1/collections', 'GET /api/v1/deck-folders', 'GET /api/v1/deck-proposals',
    'GET /api/v1/deck-copies', 'GET /api/v1/decks', 'GET /api/v1/decks/tree', 'GET /api/v1/decks/{filename}',
    'GET /api/v1/decks/{filename}/summary', 'GET /api/v1/decks/{filename}/pull-list', 'GET /api/v1/decks/{filename}/ownership',
    'GET /api/v1/decks/{filename}/export', 'GET /api/v1/decks/{filename}/suggestions', 'GET /api/v1/db/cards', 'GET /api/v1/db/cards/{card_id}',
    'GET /api/v1/db/sets', 'GET /api/v1/db/sets/{set_code}', 'GET /api/v1/banlists', 'GET /api/v1/banlists/{name}',
    'POST /api/v1/decks/summary', 'POST /api/v1/decks/{filename}/suggestions', 'POST /api/v1/deck-proposals',
}


def test_a_key_that_suggests_reaches_nothing_else_of_all_routes(api, monkeypatch):
    """Every route there is, also one that is added later: it has to be named here before such a key gets there."""
    async def catalog(*_, **__):  # the real one would be fetched, and stay for the tests after this
        return []

    for name in ("load_card_database", "get_all_sets_info", "get_set_info", "get_set_cards"):
        monkeypatch.setattr(common.ygo_service, name, catalog)

    headers = bearer(api.service.create_key('assistant', 'suggest').key)
    reached = set()
    for route in iter_routes(main.app.router.routes):
        path = getattr(route, 'path', '')
        if not path.startswith(('/api', '/media')) or path == '/api/v1/session':
            continue
        for method in getattr(route, 'methods', None) or ():
            address = re.sub(r'\{[^}]+\}', '1', path)
            answer = api.client.request(method, address, headers=headers, json={} if method not in ('GET', 'HEAD') else None)
            if answer.status_code != 403:
                reached.add(f'{method} {path}')
    assert {one for one in reached if not one.startswith('HEAD ')} == SUGGEST_MAY
    assert {one.replace('HEAD ', 'GET ') for one in reached if one.startswith('HEAD ')} <= SUGGEST_MAY


def test_a_key_that_suggests_opens_no_live_channel(api):
    headers = bearer(api.service.create_key('assistant', 'suggest').key)
    with pytest.raises(WebSocketDisconnect) as closed:
        with api.client.websocket_connect('/api/v1/live', headers=headers):
            pass
    assert closed.value.code == 1008


@pytest.mark.parametrize('path', ['/api/v1/decks/a/b/suggestions', '/api/v1/decks/a%2Fb/suggestions', '/api/v1/decks/a/suggestions/',
                                  '/api/v1/decks/a/suggestions/1/apply', '/api/v1/decks/a/suggestions%0A', '//api/v1/deck-proposals',
                                  '/api/v1/deck-proposals/1/apply', '/api/v1/undo'])
def test_a_key_that_suggests_finds_no_way_around(api, path):
    headers = bearer(api.service.create_key('assistant', 'suggest').key)
    assert api.client.post(f'http://testserver{path}', headers=headers, json={}).status_code in (403, 404, 405)
