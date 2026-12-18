import asyncio
from unittest.mock import patch

import pytest

from src.core.actor_context import DEFAULT_ACTOR, Actor, acting_as, get_current_actor
from src.services import async_utils
from src.services.async_utils import io_bound
from src.services.ygo_api import ygo_service

AGENT = Actor(kind='api_key', name='agent', key_id='k1', source='mcp')


@pytest.mark.asyncio
async def test_io_bound_carries_actor_into_worker_thread():
    with acting_as(AGENT):
        assert await io_bound(get_current_actor) == AGENT
    assert await io_bound(get_current_actor) == DEFAULT_ACTOR


@pytest.mark.asyncio
async def test_ygo_service_off_loop_work_sees_request_actor():
    with acting_as(AGENT):
        assert await ygo_service._run_off_loop(get_current_actor) == AGENT


@pytest.mark.asyncio
async def test_yugipedia_requests_run_with_request_actor():
    from src.services.yugipedia_service import yugipedia_service

    seen = []

    class Response:
        status_code = 200

        def json(self):
            return {'query': {'search': []}}

    def fake_get(*args, **kwargs):
        seen.append(get_current_actor())
        return Response()

    with patch('src.services.yugipedia_service.requests.get', side_effect=fake_get), acting_as(AGENT):
        await yugipedia_service._search_and_fetch_list('Blue-Eyes')
    assert seen and all(actor == AGENT for actor in seen)


@pytest.mark.asyncio
async def test_runtime_error_from_function_is_not_retried():
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError('from the function')

    with pytest.raises(RuntimeError, match='from the function'):
        await io_bound(boom)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_falls_back_to_thread_with_context_when_nicegui_cannot_schedule():
    async def unavailable(*args, **kwargs):
        raise RuntimeError('No NiceGUI loop')

    with patch.object(async_utils.run, 'io_bound', side_effect=unavailable), acting_as(AGENT):
        assert await io_bound(get_current_actor) == AGENT
