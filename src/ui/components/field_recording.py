"""One private recorder per scanner page, using only the existing client connection."""
import asyncio
import logging
import time

from nicegui import ui

from src.services.scanner.field_recording import CHUNK, MAX_SECONDS, Recording, _writer, preview

logger = logging.getLogger(__name__)

# Record the camera track, not a canvas driven by potentially throttled timers.
# A bounded FIFO holds only a few seconds of compressed video. The server
# pulls one piece at a time through the owning NiceGUI client.
_START = r"""(async (id, seconds, chunkSize) => {
    const video = document.getElementById('scanner-video');
    const source = video?.srcObject?.getVideoTracks().find(t => t.readyState === 'live');
    if (!source || !window.MediaRecorder || video.readyState < 2) return null;
    const type = ['video/webm;codecs=vp8', 'video/webm', 'video/mp4'].find(t =>
        MediaRecorder.isTypeSupported(t));
    if (!type) return null;
    window._fieldRecording?.dispose();
    const track = source.clone();
    try {
        if (track.getSettings().frameRate > 30)
            await track.applyConstraints({frameRate: {max: 30}});
        const recorder = new MediaRecorder(new MediaStream([track]), {
            mimeType: type, videoBitsPerSecond: 4000000
        });
        const queue = [];
        const started = performance.now();
        let buffered = 0, sequence = 0, lastPoll = started, lastBlob = started;
        let done = false, reason = null, disposed = false;
        let frames = video.getVideoPlaybackQuality?.().totalVideoFrames;
        const clock = () => ({
            browser_ms: performance.now(), epoch_ms: Date.now(), hidden: document.hidden,
            width: track.getSettings().width || video.videoWidth,
            height: track.getSettings().height || video.videoHeight,
            source_fps: source.getSettings().frameRate
        });
        const stop = why => {
            if (reason) return;
            reason = why;
            if (recorder.state !== 'inactive') recorder.stop();
        };
        const ended = () => stop('track_ended');
        source.addEventListener('ended', ended);
        const guard = setInterval(() => {
            if (performance.now() - lastPoll > 8000) dispose();
            else if (performance.now() - started > seconds * 1000) stop('duration');
            else if (source.readyState !== 'live') ended();
        }, 500);
        const release = () => {
            track.stop();
            source.removeEventListener('ended', ended);
        };
        const dispose = () => {
            disposed = true;
            stop('disconnected');
            release();
            queue.length = 0;
            clearInterval(guard);
            window.removeEventListener('pagehide', dispose);
            if (window._fieldRecording?.id === id) delete window._fieldRecording;
        };
        window.addEventListener('pagehide', dispose);
        recorder.onerror = () => { reason = 'encoder_error'; };
        recorder.onstop = () => {
            release();
            done = true;
        };
        recorder.ondataavailable = event => {
            if (disposed || !event.data.size) return;
            if (buffered + event.data.size > 6 * 1024 * 1024 || queue.length >= 32) {
                stop('backpressure');
                reason = 'backpressure';
                return;
            }
            const metrics = clock();
            metrics.gap_ms = metrics.browser_ms - lastBlob;
            metrics.timecode_ms = event.timecode;
            const count = video.getVideoPlaybackQuality?.().totalVideoFrames;
            if (Number.isFinite(count) && count >= frames && metrics.gap_ms >= 100)
                metrics.measured_fps = (count - frames) * 1000 / metrics.gap_ms;
            frames = metrics.frames = count;
            lastBlob = metrics.browser_ms;
            buffered += event.data.size;
            queue.push({blob: event.data, metrics});
        };
        const pull = async why => {
            lastPoll = performance.now();
            if (why) stop(why);
            if (!queue.length) return {done, reason};
            const head = queue[0];
            const part = head.blob.slice(0, chunkSize);
            const bytes = new Uint8Array(await part.arrayBuffer());
            if (disposed) return null;
            if (part.size === head.blob.size) queue.shift();
            else head.blob = head.blob.slice(part.size);
            buffered -= bytes.length;
            let data = '';
            for (let i=0; i<bytes.length; i+=8192)
                data += String.fromCharCode(...bytes.subarray(i, i+8192));
            return {...head.metrics, sequence: sequence++, data: btoa(data), buffered_bytes: buffered};
        };
        window._fieldRecording = {id, pull, stop, dispose, activeId: () => reason ? null : id};
        recorder.start(500);
        return {...clock(), container: type.includes('webm') ? 'webm' : 'mp4'};
    } catch (e) {
        track.stop();
        if (window._fieldRecording?.id === id) window._fieldRecording.dispose();
        return null;
    }
})"""


class FieldRecorder:
    def __init__(self, rotation):
        self.client = ui.context.client
        self.rotation = rotation
        self.session = self.task = None
        self.stop_requested = self.disconnected = False
        with ui.column().classes('gap-1 w-full text-amber-300') as self.controls:
            self.controls.set_visibility(False)
            with ui.row():
                self.start_button = ui.button('Record scanner on Mac', on_click=self.start)
                self.stop_button = ui.button('Stop recording', on_click=self.stop)
                self.stop_button.disable()
            self.status = ui.label('Off · Saves video and accepted/rejected camera JPEGs on Mac. '
                                   'Includes background tabs. No audio. 30 min / 2 GiB per run · 4 GiB total · 1 GiB free required.')
        ui.timer(0.1, self.check, once=True)
        self.client.on_disconnect(self.disconnect)

    async def check(self):
        self.controls.set_visibility(await asyncio.to_thread(preview.enabled))

    async def start(self):
        if self.task:
            return
        self.stop_requested = self.disconnected = False
        self.start_button.disable()
        self.stop_button.enable()
        self.status.set_text("Starting recording…")
        self.task = asyncio.create_task(self._run())

    async def stop(self):
        if self.task:
            self.stop_requested = True
            self.session = None
            self.status.set_text("Finishing recording…")
            self.stop_button.disable()
            await asyncio.shield(self.task)

    async def disconnect(self):
        self.disconnected = True
        self.session = None
        await self.stop()

    async def _run(self):
        session = Recording()
        loop = asyncio.get_running_loop()
        reason, complete = 'connection_error', False
        ref = f'(window._fieldRecording?.id === "{session.id}" ? window._fieldRecording : null)'
        try:
            await loop.run_in_executor(_writer, session.open)
            if self.disconnected or self.stop_requested:
                return
            info = await self.client.run_javascript(f'{_START}("{session.id}",{MAX_SECONDS},{CHUNK})', timeout=5)
            if not info:
                reason = 'camera_unavailable'
                return
            await loop.run_in_executor(_writer, session.start, info, self.rotation())
            if not self.disconnected and not self.stop_requested:
                self.session = session
            closing = None
            while not self.disconnected:
                if session.error:
                    reason = session.error
                    break
                now = time.monotonic()
                stop = 'stop' if self.stop_requested else 'duration' if now > session.deadline else ''
                if stop:
                    self.session = None
                    closing = closing or now
                    if now - closing > 12:
                        reason = 'drain_timeout'
                        break
                packet = await self.client.run_javascript(f'{ref}?.pull("{stop}")', timeout=4)
                if not packet:
                    break
                if packet.get('done'):
                    reason = packet.get('reason') or "encoder_error"
                    break
                if not packet.get('data'):
                    await asyncio.sleep(.08)
                    continue
                await loop.run_in_executor(_writer, session.append, packet, self.rotation())
                if not closing:
                    fps = packet.get('measured_fps')
                    rate = f"{fps:.1f}" if isinstance(fps, (int, float)) else "–"
                    warning = (" · Delayed video" if packet.get('gap_ms', 0) > 1500 else
                               " · Upload behind" if packet.get('buffered_bytes', 0) > 2 << 20 else "")
                    self.status.set_text(f"● Recording on Mac · {packet.get('width')}×{packet.get('height')} "
                                         f"· {rate} displayed fps · {session.size // (1 << 20)} MiB "
                                         f"· {session.attempts} attempts · Background enabled · No audio{warning}")
        except Exception as exc:
            logger.warning("Field recording stopped (%s)", type(exc).__name__)
            if isinstance(exc, OSError) and not isinstance(exc, TimeoutError):
                reason = "storage_or_lease"
        finally:
            self.session = None
            if not self.disconnected:
                try:
                    await self.client.run_javascript(f'{ref}?.dispose()', timeout=1)
                except Exception:
                    pass
            if session._fd is not None:
                try:
                    complete = await loop.run_in_executor(_writer, session.close, reason)
                except OSError:
                    reason = "storage_error"
            self.task = None
            self.stop_button.disable()
            self.start_button.enable()
            message = 'Saved' if complete else f'Incomplete ({session.error or reason})'
            self.status.set_text(f"{message} · {session.attempts} attempts · Mac recordings/{session.id}")
