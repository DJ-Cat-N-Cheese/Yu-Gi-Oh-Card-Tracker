// Private stdin/stdout protocol with replay_video.py. Use the Python entry point.
const {chromium} = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const [, , file, rotation, rate] = process.argv;
const source = fs.readFileSync(path.join(__dirname, '../../src/ui/scan.py'), 'utf8');
function section(start, stop) {
    const i = source.indexOf(start), j = source.indexOf(stop, i + 1);
    if (i < 0 || j < 0) throw Error('Scanner JavaScript section missing: ' + start);
    return source.slice(i, j);
}

async function run() {
    const browser = await chromium.launch({channel: 'chrome', headless: true});
    const input = readline.createInterface({input: process.stdin});
    try {
        const page = await browser.newPage({offline: true});
        const replies = [];
        input.on('line', reason => replies.shift()(reason));
        input.on('close', () => browser.close());
        await page.exposeFunction('decide', event => new Promise(resolve => {
            replies.push(resolve);
            process.stdout.write(JSON.stringify(event) + '\n');
        }));
        await page.setContent('<input type=file><video muted playsinline></video>');
        await page.locator('input').setInputFiles(file);
        await page.addScriptTag({content:
            'function updateHudDom() {}\n' +
            section('function _computeFrameMetrics', 'async function startCamera') +
            section('async function captureSingleFrame', 'function showScanOverlay')
        });
        console.log(JSON.stringify({event: 'start', rotation: Number(rotation), rate: Number(rate)}));
        const result = await page.evaluate(async ({rotation, rate}) => {
            const video = window.scannerVideo = document.querySelector('video');
            const pending = new Set();
            let attempts = 0;
            window.emitEvent = (name, data) => {
                if (name !== 'hands_free_frame') return;
                const m = data.metrics;
                const job = window.decide({
                    event: 'attempt', index: ++attempts, media_s: video.currentTime,
                    attempt_ms: data.attempt, browser_trigger: data.trigger,
                    gap_ms: m.gap_ms, max_gap_ms: m.max_gap_ms, stable_ticks: m.stable_ticks,
                    absent_ms: m.absent_ms, has_previous: !!data.previous_b64, jpeg: data.image_b64
                }).then(reason => {
                    if (['blurry', 'cooldown', 'queue_full'].includes(reason))
                        retryHandsFreeCapture(data.attempt, {
                            blurry: 'Out of focus', cooldown: 'Waiting', queue_full: 'Queue full'
                        }[reason]);
                });
                pending.add(job);
                job.finally(() => pending.delete(job));
            };
            video.src = URL.createObjectURL(document.querySelector('input').files[0]);
            video.playbackRate = rate;
            setHandsFreeConfig(true, false, false, rotation);
            const ended = new Promise((resolve, reject) => {
                video.onended = resolve;
                video.onerror = () => reject(Error('Video could not be decoded'));
            });
            await video.play();
            startHandsFreeLoop();
            await ended;
            stopHandsFreeLoop();
            await Promise.all(pending);
            URL.revokeObjectURL(video.src);
            const quality = video.getVideoPlaybackQuality();
            return {event: 'end', media_s: video.currentTime, attempts,
                    frames: quality.totalVideoFrames, dropped: quality.droppedVideoFrames};
        }, {rotation: Number(rotation), rate: Number(rate)});
        console.log(JSON.stringify(result));
    } finally {
        input.close();
        await browser.close();
    }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
