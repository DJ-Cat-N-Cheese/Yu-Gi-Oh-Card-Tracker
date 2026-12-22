import { useEffect, useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import { type RecordingState, recordingType, sharePicture, takePicture } from "../../data/recorder";
import { recordingWords, useRecording } from "../../data/useRecording";
import { Button } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { type CameraStatus, cameraPossible, useCamera } from "../../ui/useCamera";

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
  const recorder = useRecording(video, rotation);
  const recording = recorder.state;
  const [isStarting, setStarting] = useState(false);
  const stopSharing = useRef<() => void>(undefined);
  const [isSharing, setSharing] = useState(false);
  const [problem, setProblem] = useState<string>();
  const isHere = useRef(true);
  useEffect(() => {
    isHere.current = true;
    return () => {
      isHere.current = false;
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
      const taken = recorder.mark();
      onPicture(await takePicture(element), taken);
    });
  const close = () => {
    recorder.stop();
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
              ? <Button busy={recording.isEnding} onClick={recorder.stop}>Stop recording</Button>
              : <Button busy={isStarting || recorder.isStarting} onClick={() => void recorder.start()}>Record</Button>)}
            {canKeep && (isSharing
              ? <Button onClick={() => stopSharing.current?.()}>Stop sharing</Button>
              : <Button busy={isStarting} onClick={() => void share()}>Share picture</Button>)}
            <Button look="quiet" onClick={close}>Close camera</Button>
          </>
        ) : <Button busy={camera.status === "starting"} onClick={() => void camera.start()}>Open camera</Button>}
      </div>
      {recording && <Progress recording={recording} />}
      {isSharing && <p className="small">The present picture is kept in {FOLDER}/latest.json</p>}
      {(problem ?? recorder.problem) && <Note kind="bad">{problem ?? recorder.problem}</Note>}
      {isOn && !canKeep && <p className="small">To record, make the private folder {FOLDER} on the computer with the scanner, with the rights 700.</p>}
    </div>
  );
}

function Progress({ recording }: { recording: RecordingState }) {
  return <p className="small"><b>{recording.isEnding ? "Saving" : "Recording"}</b> {recordingWords(recording)}</p>;
}
