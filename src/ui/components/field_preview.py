"""One page-owned preview loop. No camera access outside the existing scanner video."""
import asyncio

from nicegui import ui

from src.services.scanner.field_preview import preview

# Poll the owning client only. There is no queued stream of frames to replay after Stop.
_FRAME = """(() => {
    const video = document.getElementById('scanner-video');
    if (document.hidden || !video?.getClientRects().length || video.paused ||
        video.readyState < 2 || !video.srcObject?.getVideoTracks().some(t => t.readyState === 'live'))
        return null;
    const c = document.createElement('canvas');
    const scale = Math.min(1, 1280 / video.videoWidth, 720 / video.videoHeight);
    c.width = Math.round(video.videoWidth * scale);
    c.height = Math.round(video.videoHeight * scale);
    c.getContext('2d').drawImage(video, 0, 0, c.width, c.height);
    return c.toDataURL('image/jpeg', 0.87);
})()"""


def mount_field_preview(rotation):
    client = ui.context.client
    owner = None

    async def stop():
        nonlocal owner
        token, owner = owner, None
        timer.deactivate()
        start_button.enable()
        stop_button.disable()
        status.set_text('Preview off · Mac keeps only the latest frame during sharing (10 min max)')
        if token is not None:
            await asyncio.to_thread(preview.stop, token)

    async def start():
        nonlocal owner
        if owner is not None:
            return
        token = owner = object()
        start_button.disable()
        stop_button.enable()
        try:
            granted = await asyncio.to_thread(preview.start, token)
            if owner is not token:
                await asyncio.to_thread(preview.stop, token)
            elif granted:
                status.set_text('● Sharing scanner video with Mac · No audio · 10 min max')
                timer.activate()
            else:
                await stop()
                ui.notify('Preview unavailable or in use', type='warning')
        except OSError:
            await stop()

    async def tick():
        token = owner
        if token is None:
            return
        try:
            angle = int(rotation())
            url = await client.run_javascript(_FRAME, timeout=2)
            if token is owner and await asyncio.to_thread(preview.save, token, url, angle):
                return
        except (TimeoutError, OSError, RuntimeError, ValueError):
            pass
        if owner is token:
            await stop()

    async def check():
        try:
            controls.set_visibility(await asyncio.to_thread(preview.prepare))
        except OSError:
            controls.set_visibility(False)

    with ui.column().classes('gap-1 w-full').style('color: #fbbf24') as controls:
        controls.set_visibility(False)
        with ui.row():
            start_button = ui.button('Share scanner video with Mac', on_click=start)
            stop_button = ui.button('Stop sharing', on_click=stop)
            stop_button.disable()
        status = ui.label('Preview off · Mac keeps only the latest frame during sharing (10 min max)')
    timer = ui.timer(0.5, tick, active=False)
    ui.timer(0.1, check, once=True)
    client.on_disconnect(stop)
