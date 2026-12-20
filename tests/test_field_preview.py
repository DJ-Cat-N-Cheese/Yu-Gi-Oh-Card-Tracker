import base64
import io
import json
import os
from unittest.mock import patch

import pytest
from PIL import Image

from src.services.scanner.field_preview import FieldPreview


def frame(width=640):
    buf = io.BytesIO()
    Image.new('RGB', (width, 360)).save(buf, 'JPEG')
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()


@pytest.mark.skipif(os.name != 'posix', reason='Mac lab')
def test_private_preview(tmp_path):
    p = FieldPreview(tmp_path / 'lab')
    a, b = object(), object()
    assert not p.start(a)
    p.directory.mkdir(mode=0o700)
    assert p.start(a) and not p.start(b)
    assert not p.save(b, frame(), 0)
    assert p.save(a, frame(1920), 0)
    assert p.pause(a)
    assert not p.save(a, frame(1921), 0)
    assert not p.save(a, frame(), 45)
    assert not p.save(a, 'data:image/jpeg;base64,????', 0)
    assert not p.latest.exists()
    assert p.save(a, frame(), 180)
    assert p.save(a, frame(), 90)
    assert list(p.directory.iterdir()) == [p.latest]
    assert json.loads(p.latest.read_text())['rotation'] == 90
    p.stop(a)
    assert not p.latest.exists()
    assert p.start(b) and p.save(b, frame(), 0)
    p.stop(a)
    assert p.latest.exists() and not p.save(a, frame(), 0)
    with patch('src.services.scanner.field_preview.time.monotonic', return_value=1e15):
        assert not p.save(b, frame(), 0)
    assert not p.latest.exists()
    p.directory.chmod(0o755)
    assert not p.start(a)


@pytest.mark.skipif(os.name != 'posix', reason='Mac lab')
def test_idle_expiry_and_crash_cleanup(tmp_path):
    p = FieldPreview(tmp_path / 'lab')
    p.directory.mkdir(mode=0o700)
    p.latest.write_text('stale')
    (p.directory / '.pending').write_text('interrupted')
    assert p.prepare()
    assert not list(p.directory.iterdir())

    a, b = object(), object()
    with patch('src.services.scanner.field_preview.threading.Timer') as timer:
        assert p.start(a) and p.save(a, frame(), 0)
        delay, expire = timer.call_args.args
        assert delay == 3600
        timer.return_value.start.assert_called_once()
        args = timer.call_args.kwargs['args']
        second = FieldPreview(p.directory)
        assert second.prepare() and not second.start(b)
        assert p.latest.exists()
        expire(*args)  # No next poll or save required.
        assert not p.latest.exists()
        assert p.start(b) and p.save(b, frame(), 180)
        expire(*args)
        assert p.latest.exists()
        p.stop(b)
        assert not p.latest.exists()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != 'posix', reason='Mac lab')
async def test_background_interruption_resumes_without_rearming(tmp_path):
    from unittest.mock import AsyncMock, MagicMock

    from src.ui.components import field_preview as component

    p = FieldPreview(tmp_path / 'lab')
    p.directory.mkdir(mode=0o700)
    ui = MagicMock()
    client = ui.context.client
    client.run_javascript = AsyncMock(side_effect=[frame(), TimeoutError(), 'waiting', frame(), None])
    angle = 180
    with patch.object(component, 'preview', p), patch.object(component, 'ui', ui):
        component.mount_field_preview(lambda: angle)
        start = ui.button.call_args_list[0].kwargs['on_click']
        tick = ui.timer.call_args_list[0].args[1]
        await start()
        await tick()
        assert json.loads(p.latest.read_text())['rotation'] == 180
        deadline = p._deadline
        await tick()
        assert not p.latest.exists()
        await tick()
        assert not p.latest.exists()
        angle = 270
        await tick()
        assert json.loads(p.latest.read_text())['rotation'] == 270
        assert p._deadline == deadline
        await tick()
        assert not p.latest.exists() and p._owner is None
        await start()
        await client.on_disconnect.call_args.args[0]()
        assert p._owner is None
