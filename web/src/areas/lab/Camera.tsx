import { useEffect, useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import { Button } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { say } from "../../ui/say";
import { type CameraStatus, cameraPossible, useCamera } from "../../ui/useCamera";
import { record, type Recorder, type RecordingState, recordingType, sharePicture, takePicture } from "./recorder";

const PROBLEMS: Partial<Record<CameraStatus, string>> = {
  blocked: "The browser does not allow the camera. Allow it in the settings of this page.",
  none: "No camera found.",
  gone: "The camera is gone. Plug it in again, or close other programs that use it.",
};
const FOLDER = "~/.openyugi-field-preview";

interface CameraProps {
  /** Whether the private folder for pictures and recordings is there. */
  canKeep: boolean;
  rotation: number;
  onPicture: (file: File, taken: { recording: string; browser_ms: number } | undefined) => void;
}

/** The camera of this device: one picture for the scanner, a recording, and its present picture for programs on the computer. */
export function Camera({ canKeep, rotation, onPicture }: CameraProps) {
  const video = useRef<HTMLVideoElement>(null);
  const turned = useRef(rotation);
  useEffect(() => {
    turned.current = rotation;
  }, [rotation]);
  const camera = useCamera(video);
  const isOn = camera.status === "on";
  const recorder = useRef<Recorder>(undefined);
  const [recording, setRecording] = useState<RecordingState>();
  const [isStarting, setStarting] = useState(false);
  const stopSharing = useRef<() => void>(undefined);
  const [isSharing, setSharing] = useState(false);
  const [problem, setProblem] = useState<string>();
  const isHere = useRef(true);
  useEffect(() => {
    isHere.current = true;
    return () => {
      isHere.current = false;
      recorder.current?.stop(); // what is still in memory goes on being sent
      stopSharing.current?.();
    };
  }, []);

  const run = async (begin: (element: HTMLVideoElement) => Promise<void>) => {
    setStarting(true);
    setProblem(undefined);
    try {
      await begin(video.current!);
    } catch (error) {
      setProblem(messageOf(error));
    }
    setStarting(false);
  };
  const startRecording = () =>
    run(async (element) => {
      const mine = await record(element, () => turned.current, setRecording, (result, why) => {
        recorder.current = undefined;
        setRecording(undefined);
        if (result?.complete) say(`Saved in recordings/${mine.id}`);
        else say(`The recording is not complete. ${why ?? `Reason: ${(result?.reason ?? "unknown").replaceAll("_", " ")}.`} What arrived is in recordings/${mine.id}`, { bad: true });
      });
      recorder.current = mine;
      if (!isHere.current) mine.stop();
    });
  const share = () =>
    run(async (element) => {
      const stop = await sharePicture(element, () => turned.current, () => {
        stopSharing.current = undefined;
        setSharing(false);
      });
      stopSharing.current = stop;
      setSharing(true);
      if (!isHere.current) stop();
    });
  const picture = () =>
    run(async (element) => {
      const taken = recording && !recording.isEnding ? { recording: recording.id, browser_ms: performance.now() } : undefined;
      onPicture(await takePicture(element), taken);
    });
  const close = () => {
    recorder.current?.stop();
    stopSharing.current?.();
    camera.stop();
  };

  if (!cameraPossible()) return <p className="small">The camera needs an address with https.</p>;
  return (
    <div className="lab-camera">
      <video ref={video} hidden={!isOn} muted playsInline aria-label="Camera" />
      {PROBLEMS[camera.status] && <Note kind="warn">{PROBLEMS[camera.status]}</Note>}
      {isOn && camera.devices.length > 1 && !recording && (
        <Select label="Camera" value={camera.device} onChange={({ target }) => void camera.start(target.value)}>
          {camera.devices.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
        </Select>
      )}
      <div className="lab-line">
        {isOn ? (
          <>
            <Button look="main" busy={isStarting} onClick={() => void picture()}>Take picture</Button>
            {canKeep && recordingType() && (recording
              ? <Button busy={recording.isEnding} onClick={() => recorder.current?.stop()}>Stop recording</Button>
              : <Button busy={isStarting} onClick={() => void startRecording()}>Record</Button>)}
            {canKeep && (isSharing
              ? <Button onClick={() => stopSharing.current?.()}>Stop sharing</Button>
              : <Button busy={isStarting} onClick={() => void share()}>Share picture</Button>)}
            <Button look="quiet" onClick={close}>Close camera</Button>
          </>
        ) : <Button busy={camera.status === "starting"} onClick={() => void camera.start()}>Open camera</Button>}
      </div>
      {recording && <Progress recording={recording} />}
      {isSharing && <p className="small">The present picture is kept in {FOLDER}/latest.json</p>}
      {problem && <Note kind="bad">{problem}</Note>}
      {isOn && !canKeep && <p className="small">To record, make the private folder {FOLDER} on the computer with the scanner, with the rights 700.</p>}
    </div>
  );
}

function Progress({ recording: { seconds, width, height, rate, bytes, attempts, behind, isEnding } }: { recording: RecordingState }) {
  const words = [
    `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`, width > 0 && `${width} × ${height}`, rate !== undefined && `${rate.toFixed(0)} pictures a second`,
    `${(bytes / 1e6).toFixed(1)} MB`, attempts > 0 && `${attempts} ${attempts === 1 ? "picture" : "pictures"} taken`, behind > 5 && "the line is slow",
  ].filter(Boolean).join(", ");
  return <p className="small"><b>{isEnding ? "Saving" : "Recording"}</b> {words}</p>;
}
