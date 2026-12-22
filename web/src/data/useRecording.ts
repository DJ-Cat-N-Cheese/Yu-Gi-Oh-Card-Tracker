import { type RefObject, useCallback, useEffect, useRef, useState } from "react";

import { messageOf } from "../api/errors";
import { say } from "../ui/say";
import { record, type Recorder, type RecordingState } from "./recorder";

export interface Recording {
  /** Undefined: nothing is recorded. */
  state: RecordingState | undefined;
  isStarting: boolean;
  problem: string | undefined;
  start: () => Promise<void>;
  stop: () => void;
  /** For a picture taken now: the recording it belongs to. */
  mark: () => { recording: string; browser_ms: number } | undefined;
}

/** Records the camera shown in `video` for the scanner tests. Leaving the page ends it; what is still in memory goes on being sent. */
export function useRecording(video: RefObject<HTMLVideoElement | null>, rotation: number): Recording {
  const turned = useRef(rotation);
  useEffect(() => {
    turned.current = rotation;
  }, [rotation]);
  const recorder = useRef<Recorder>(undefined);
  const now = useRef<RecordingState>(undefined);
  const isHere = useRef(true);
  const [state, setState] = useState<RecordingState>();
  const [isStarting, setStarting] = useState(false);
  const [problem, setProblem] = useState<string>();
  useEffect(() => {
    isHere.current = true;
    return () => {
      isHere.current = false;
      recorder.current?.stop();
    };
  }, []);
  const tell = (next: RecordingState | undefined) => {
    now.current = next;
    setState(next);
  };
  const start = async () => {
    setStarting(true);
    setProblem(undefined);
    try {
      const mine = await record(video.current!, () => turned.current, tell, (result, why) => {
        recorder.current = undefined;
        tell(undefined);
        if (result?.complete) say(`Saved in recordings/${mine.id}`);
        else say(`The recording is not complete. ${why ?? WHY[result?.reason ?? ""] ?? "It ended early."} What arrived is in recordings/${mine.id}`, { bad: true });
      });
      recorder.current = mine;
      if (!isHere.current) mine.stop();
    } catch (error) {
      setProblem(messageOf(error));
    }
    setStarting(false);
  };
  const mark = useCallback(() => (now.current && !now.current.isEnding ? { recording: now.current.id, browser_ms: performance.now() } : undefined), []);
  return { state, isStarting, problem, start, stop: () => recorder.current?.stop(), mark };
}

const WHY: Record<string, string> = {
  backpressure: "The line is too slow for the video.",
  writer_backpressure: "The disk of the server is too slow.",
  storage_or_lease: "The server has no more room.",
  storage_error: "The server could not save everything.",
  encoder_error: "The browser stopped recording.",
  track_ended: "The camera was switched off.",
  disconnected: "The connection was lost.",
  pending_limit: "Too many pictures were waiting to be read.",
};

/** Time, size and what else is worth knowing about a running recording. */
export function recordingWords({ seconds, width, height, rate, bytes, attempts, behind }: RecordingState): string {
  return [
    `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`, width > 0 && `${width} × ${height}`, rate !== undefined && `${rate.toFixed(0)} pictures a second`,
    `${(bytes / 1e6).toFixed(1)} MB`, attempts > 0 && `${attempts} ${attempts === 1 ? "picture" : "pictures"} taken`, behind > 5 && "the line is slow",
  ].filter(Boolean).join(", ");
}
