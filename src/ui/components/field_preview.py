"""One page-owned preview loop. No camera access outside the existing scanner video."""
import asyncio

from nicegui import ui

from src.services.scanner.field_preview import MAX_SECONDS, preview

_DURATION = f'{MAX_SECONDS // 60} min max'
_OFF = f'Preview off · If enabled, sharing continues in the background · Latest frame only · {_DURATION}'
_LIVE = f'● Sharing scanner video with Mac, including in the background · No audio · {_DURATION}'
_WAITING = f'● Sharing enabled in background · Waiting for fresh video · {_DURATION}'


# Poll the owning client only. There is no queued stream of frames to replay after Stop.
_FRAME = """(() => {
    const video = document.getElementById('scanner-video');
    const track = video?.srcObject?.getVideoTracks().find(t => t.readyState === 'live');
    if (!track || video.ended) return null;
    if (track.muted || !track.enabled || video.paused || video.readyState < 2 ||
        !video.videoWidth || !video.videoHeight || video.currentTime === video._lastPreviewTime)
        return 'waiting';
    video._lastPreviewTime = video.currentTime;
    const c = document.createElement('canvas');
    const scale = Math.min(1, 1920 / video.videoWidth, 1080 / video.videoHeight);
    c.width = Math.round(video.videoWidth * scale);
    c.height = Math.round(video.videoHeight * scale);
    c.getContext('2d').drawImage(video, 0, 0, c.width, c.height);
    for (const q of [0.92, 0.82, 0.65, 0.48, 0.3]) {
        const url = c.toDataURL('image/jpeg', q);
        if (url.length <= 940000) return url;
    }
    return 'waiting';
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
        status.set_text(_OFF)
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
                status.set_text(_LIVE)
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
            try:
                url = await client.run_javascript(_FRAME, timeout=2)
            except TimeoutError:
                url = 'waiting'
            if token is not owner:
                return
            if url == 'waiting':
                active = await asyncio.to_thread(preview.pause, token)
                label = _WAITING
            else:
                active = await asyncio.to_thread(preview.save, token, url, angle)
                label = _LIVE
            if active and token is owner:
                status.set_text(label)
                return
        except (OSError, RuntimeError, ValueError):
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
        status = ui.label(_OFF)
    timer = ui.timer(0.5, tick, active=False)
    ui.timer(0.1, check, once=True)
    client.on_disconnect(stop)
    ui.on('hands_free_camera_error', stop)
    return stop
