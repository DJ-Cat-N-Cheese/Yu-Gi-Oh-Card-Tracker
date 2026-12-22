import { api, take } from "../api/client";
import { ApiError, messageOf } from "../api/errors";
import type { components } from "../api/schema";

type Schemas = components["schemas"];
type Reason = Schemas["LabRecordingEnd"]["reason"];

export interface RecordingState {
  id: string;
  seconds: number;
  width: number;
  height: number;
  /** Pictures a second, as shown. */
  rate: number | undefined;
  bytes: number;
  attempts: number;
  /** Seconds of video that wait for the line. */
  behind: number;
  isEnding: boolean;
}
export interface Recorder {
  id: string;
  stop: () => void;
}

const TYPES = ["video/webm;codecs=vp8", "video/webm", "video/mp4"];
const PIECE_MS = 500;
const BITS_PER_SECOND = 4_000_000;
/** What may wait in memory, about a minute. A slower line ends the recording; the camera never waits. */
const MOST_WAITING = 32 * 1024 * 1024;
const RETRY_MS = 1_000;
const GIVE_UP_MS = 55_000; // the server waits a minute

export const NOT_HERE = "This browser cannot record video.";
export const recordingType = (): string | undefined => (typeof MediaRecorder === "undefined" ? undefined : TYPES.find((type) => MediaRecorder.isTypeSupported(type)));

function base64(bytes: Uint8Array): string {
  let text = "";
  for (let start = 0; start < bytes.length; start += 8192) text += String.fromCharCode(...bytes.subarray(start, start + 8192));
  return btoa(text);
}

const later = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Until the server has it, for as long as the server waits. Only what it cannot answer now is sent again. */
async function surely<T>(send: () => Promise<T>): Promise<T> {
  for (const start = performance.now(); ; ) {
    try {
      return await send();
    } catch (error) {
      const isFinal = error instanceof ApiError && (error.status < 500 || error.status === 507) && ![401, 429].includes(error.status);
      if (isFinal || performance.now() - start > GIVE_UP_MS) throw error;
      await later(RETRY_MS);
    }
  }
}

/**
 * Records the camera on the computer the scanner runs on. The camera itself is recorded, not what the page draws, so it
 * goes on in the background as far as the browser allows. It outlives the page of the lab: leaving it ends the
 * recording properly. Only closing the tab leaves an incomplete one.
 */
export async function record(video: HTMLVideoElement, rotation: () => number, tell: (state: RecordingState) => void, done: (result: Schemas["LabRecording"] | undefined, problem?: string) => void): Promise<Recorder> {
  const source = (video.srcObject as MediaStream | null)?.getVideoTracks().find(({ readyState }) => readyState === "live");
  const type = recordingType();
  if (!source || !type) throw new Error("The camera cannot be recorded here.");
  const clip = () => {
    const { width = video.videoWidth, height = video.videoHeight } = track.getSettings();
    const fps = source.getSettings().frameRate;
    return { rotation: rotation(), browser_ms: performance.now(), epoch_ms: Date.now(), width, height, ...(fps && { source_fps: fps }) };
  };
  const track = source.clone();
  let recorder: MediaRecorder;
  let started: Schemas["LabRecordingStarted"];
  try {
    if ((track.getSettings().frameRate ?? 0) > 30) await track.applyConstraints({ frameRate: { max: 30 } });
    recorder = new MediaRecorder(new MediaStream([track]), { mimeType: type, videoBitsPerSecond: BITS_PER_SECOND });
    started = await take(api.POST("/api/v1/scan/lab/recordings", { body: { ...clip(), container: type.startsWith("video/mp4") ? "mp4" : "webm" } }));
  } catch (error) {
    track.stop();
    throw error;
  }
  const { id, max_seconds: seconds, chunk_bytes: size } = started;
  const path = { recording: id };
  const waiting: { blob: Blob; metrics: Omit<Schemas["LabChunk"], "sequence" | "data"> }[] = [];
  const since = performance.now();
  let state: RecordingState = { id, seconds: 0, width: 0, height: 0, rate: undefined, bytes: 0, attempts: 0, behind: 0, isEnding: false };
  let [buffered, lastPiece, frames] = [0, since, video.getVideoPlaybackQuality().totalVideoFrames];
  let reason: Reason | undefined;
  let isRecorded = false;
  let news: (() => void) | undefined;
  let isDone = false; // the last piece of video can come after the end
  const update = (change: Partial<RecordingState>) => isDone || tell((state = { ...state, ...change, seconds: Math.floor((performance.now() - since) / 1000) }));

  const stop = (why: Reason): void => {
    if (reason) return;
    reason = why;
    if (recorder.state !== "inactive") recorder.stop();
    update({ isEnding: true });
  };
  const gone = () => stop("track_ended");
  const guard = setInterval(() => {
    if (source.readyState !== "live") gone(); // `stop()` of a page tells nobody
    else if (performance.now() - since > seconds * 1000) stop("duration");
  }, 500);
  source.addEventListener("ended", gone);
  const closing = () => void api.POST("/api/v1/scan/lab/recordings/{recording}/end", { params: { path }, body: { reason: "disconnected" }, keepalive: true }).catch(() => {});
  window.addEventListener("pagehide", closing);

  recorder.addEventListener("error", () => stop("encoder_error"));
  recorder.addEventListener("stop", () => {
    track.stop();
    reason ??= "encoder_error"; // it ended by itself
    isRecorded = true;
    news?.();
  });
  recorder.addEventListener("dataavailable", ({ data, timecode }) => {
    if (data.size === 0 || isDone || reason === "backpressure") return;
    if (buffered + data.size > MOST_WAITING) return stop("backpressure");
    const now = clip();
    const gap = now.browser_ms - lastPiece;
    const count = video.getVideoPlaybackQuality().totalVideoFrames;
    const rate = count >= frames && gap >= 100 ? ((count - frames) * 1000) / gap : undefined;
    [lastPiece, frames, buffered] = [now.browser_ms, count, buffered + data.size];
    waiting.push({ blob: data, metrics: { ...now, gap_ms: gap, hidden: document.hidden, frames: count, ...(Number.isFinite(timecode) && { timecode_ms: timecode }), ...(rate !== undefined && { measured_fps: rate }) } });
    update({ width: now.width, height: now.height, rate, behind: (waiting.length * PIECE_MS) / 1000 });
    news?.();
  });

  async function send(): Promise<Schemas["LabRecording"]> {
    for (let sequence = 0; ; ) {
      const first = waiting[0];
      if (!first) {
        if (isRecorded) break;
        await new Promise<void>((resolve) => (news = resolve));
        continue;
      }
      const part = first.blob.slice(0, size);
      const data = base64(new Uint8Array(await part.arrayBuffer()));
      const body = { ...first.metrics, sequence, data, buffered_bytes: buffered - part.size };
      const { bytes, attempts } = await surely(() => take(api.POST("/api/v1/scan/lab/recordings/{recording}/chunks", { params: { path }, body })));
      sequence++;
      buffered -= part.size;
      if (part.size === first.blob.size) waiting.shift();
      else first.blob = first.blob.slice(part.size);
      update({ bytes, attempts, behind: (waiting.length * PIECE_MS) / 1000 });
    }
    return surely(() => take(api.POST("/api/v1/scan/lab/recordings/{recording}/end", { params: { path }, body: { reason: reason! } })));
  }
  recorder.start(PIECE_MS);
  void send()
    .then(
      (result) => {
        isDone = true;
        done(result);
      },
      (error: unknown) => {
        isDone = true;
        stop("disconnected");
        done(undefined, messageOf(error));
      },
    )
    .finally(() => {
      clearInterval(guard);
      source.removeEventListener("ended", gone);
      window.removeEventListener("pagehide", closing);
    });
  return { id, stop: () => stop("stop") };
}

// --------------------------------------------------------------------------- one picture

const LONGEST = 1920;
const MOST_PIXELS = 1920 * 1080;
const QUALITIES = [0.92, 0.82, 0.65, 0.48, 0.3];

function drawn(video: HTMLVideoElement): HTMLCanvasElement {
  const { videoWidth: width, videoHeight: height } = video;
  const scale = Math.min(1, LONGEST / Math.max(width, height), Math.sqrt(MOST_PIXELS / (width * height)));
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(width * scale);
  canvas.height = Math.floor(height * scale);
  canvas.getContext("2d")!.drawImage(video, 0, 0, canvas.width, canvas.height);
  return canvas;
}

/** As a file that also fits into a recording. */
export async function takePicture(video: HTMLVideoElement): Promise<File> {
  const canvas = drawn(video);
  for (const quality of QUALITIES) {
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
    if (blob && (blob.size <= 720_000 || quality === QUALITIES.at(-1))) return new File([blob], "camera.jpg", { type: "image/jpeg" });
  }
  throw new Error("The picture could not be taken.");
}

const SHARE_MS = 500;
const SHARE_QUIET_MS = 15_000;
const LONGEST_URL = 940_000;

/** Keeps the present picture on the computer the scanner runs on, until `stop`. An upright picture stays within 1080 lines, as the readers expect. */
export async function sharePicture(video: HTMLVideoElement, rotation: () => number, ended: () => void): Promise<() => void> {
  const { id } = await take(api.POST("/api/v1/scan/lab/picture"));
  const params = { path: { shared: id } };
  const over = new AbortController();
  let last = -1;
  let answered = Date.now();
  const image = (): string | null => {
    if (video.readyState < 2 || video.paused || video.currentTime === last) return null;
    last = video.currentTime;
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 1920 / video.videoWidth, 1080 / video.videoHeight);
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.getContext("2d")!.drawImage(video, 0, 0, canvas.width, canvas.height);
    for (const quality of QUALITIES) {
      const url = canvas.toDataURL("image/jpeg", quality);
      if (url.length <= LONGEST_URL) return url;
    }
    return null;
  };
  const end = (): void => {
    if (over.signal.aborted) return;
    over.abort();
    window.removeEventListener("pagehide", stop);
    ended();
  };
  const stop = (): void => {
    if (over.signal.aborted) return;
    end();
    void api.DELETE("/api/v1/scan/lab/picture/{shared}", { params, keepalive: true }).catch(() => {});
  };
  window.addEventListener("pagehide", stop);
  void (async () => {
    while (!over.signal.aborted) {
      try {
        await take(api.PUT("/api/v1/scan/lab/picture/{shared}", { params, body: { image: image(), rotation: rotation() } }));
        answered = Date.now();
      } catch (error) {
        if (error instanceof ApiError && error.status < 500 && ![401, 429].includes(error.status)) return end();
      }
      await later(SHARE_MS);
      // After sleep or without a connection it does not go on by itself; the server has removed the picture by then.
      if (Date.now() - answered > SHARE_QUIET_MS) stop();
    }
  })();
  return stop;
}
