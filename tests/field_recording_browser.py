"""Manual integration smoke test. Needs local Node Playwright, Chrome and ffprobe.

Run from the checkout with PYTHONPATH=. python tests/field_recording_browser.py.
Only a synthetic moving canvas is recorded, in a temporary private directory.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


def serve():
    import base64
    from nicegui import ui
    from src.ui.scan import ScanPage
    from src.services.scanner.capture_gate import CaptureGate
    from src.services.scanner.manager import ScannerManager
    from src.services.scanner.field_recording import record_result
    from src.ui.components.field_recording import FieldRecorder, preview
    preview.directory = Path.cwd()

    @ui.page('/')
    def page():
        ui.element('video').props('id=scanner-video autoplay muted playsinline')
        scanner = ScanPage.__new__(ScanPage)
        scanner.capture_gate = CaptureGate()
        scanner.field_recorder = FieldRecorder(lambda: 90)
        manager = ScannerManager()

        async def capture(e):
            content, prior = [base64.b64decode(e.args[k].split(',')[1]) for k in ('image_b64', 'previous_b64')]
            options = {'rotation': 90}

            def enqueue(reason):
                options['gate_reason'] = reason
                return manager.submit_frame_burst([prior, content], options)

            _, request = await scanner._submit_camera(content, 'initial_present', options, enqueue,
                                                       metrics=e.args['metrics'], prior=prior)
            if request:
                # The test ends at the queue boundary, without loading a recognition model.
                record_result(manager.scan_queue.pop(0).options, failure='test')

        ui.on('hands_free_frame', capture)

    ui.run(host='127.0.0.1', port=int(sys.argv[1]), show=False, reload=False)


BROWSER = """
const { chromium } = require('playwright');
(async () => {
    const browser = await chromium.launch({channel:'chrome', headless:true});
    try {
        const page = await browser.newPage();
        page.on('pageerror', console.error);
        for (let i=0; i<50; i++) {
            try { await page.goto(process.argv[1]); break; } catch { await page.waitForTimeout(100); }
        }
        await page.locator('#scanner-video').waitFor({state:'attached'});
        await page.evaluate(async () => {
            const canvas = document.createElement('canvas');
            canvas.width = 1920; canvas.height = 1080;
            const ctx = canvas.getContext('2d');
            const art = canvas.cloneNode(), brush = art.getContext('2d');
            let x = 0;
            for (let i=0; i<16000; i++) {
                brush.fillStyle = 'hsl('+(i*17%360)+' 80% 50%)';
                brush.fillRect((i*73)%1920,(i*1831)%1080,25,23);
            }
            window.propose = () => {
                const id = window._fieldRecording.activeId(), ts = performance.now();
                const image = canvas.toDataURL('image/jpeg',.65);
                emitEvent('hands_free_frame', {image_b64:image,previous_b64:canvas.toDataURL('image/jpeg',.36),
                    metrics:{recording_session:id,previous_session:id,browser_ms:ts,previous_ms:ts,epoch_ms:Date.now()}});
            };
            setInterval(() => {
                ctx.drawImage(art,0,0);
                ctx.drawImage(art,0,(x*74)%780,1920,300,0,0,1920,300);
                ctx.fillStyle = '#fc5'; ctx.fillRect((x++*20)%1920,150,360,150);
            }, 40);
            const el = document.getElementById('scanner-video');
            el.srcObject = canvas.captureStream(25);
            await el.play();
        });
        await page.getByText('Record scanner on Mac', {exact:true}).click();
        await page.waitForTimeout(1200);
        await page.evaluate(()=>window.propose());
        await page.waitForTimeout(300);
        await page.evaluate(()=>window.propose());
        await page.waitForTimeout(3000);
        console.log(await page.locator('body').innerText());
        await page.getByText('Stop recording', {exact:true}).click({timeout:3000});
        await page.getByText(/^Saved/).waitFor({timeout:8000});
        console.log(await page.locator('body').innerText());
    } finally { await browser.close(); }
})().catch(err=>{console.error(err); process.exitCode=1;});
"""


def run():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory() as root:
        worker = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), str(port)], cwd=root)
        try:
            subprocess.run(['node', '-e', BROWSER, f'http://127.0.0.1:{port}'], check=True, timeout=40)
            folder, = (Path(root) / 'recordings').iterdir()
            events = list(map(json.loads, (folder / 'events.jsonl').read_text().splitlines()))
            assert events[-1]['complete'] and events[-1]['chunks'] > 2
            proposals = [e for e in events if e['event'] == 'attempt']
            print(events[-1], [e['reason'] for e in proposals])
            assert [e['accepted'] for e in proposals] == [True, False]
            assert all((folder / e[k]).exists() for e in proposals for k in ('primary', 'previous'))
            result, = [e for e in events if e['event'] == 'result']
            assert result['attempt_id'] == proposals[0]['attempt_id']
            info = subprocess.check_output(['ffprobe', '-v', 'error', '-count_frames', '-show_streams',
                                            '-of', 'json', str(folder / 'camera.webm')])
            stream, = json.loads(info)['streams']
            print(stream['codec_name'], stream['width'], stream['height'], stream['nb_read_frames'])
            assert stream['width'] == 1920 and stream['height'] == 1080
            assert int(stream['nb_read_frames']) > 40
        finally:
            worker.terminate()
            worker.wait(timeout=10)


if __name__ == '__main__':
    serve() if len(sys.argv) > 1 else run()
