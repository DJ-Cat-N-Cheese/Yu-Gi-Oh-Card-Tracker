import { useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import { NOT_HERE, type RecordingState, recordingType, takePicture } from "../../data/recorder";
import { recordingWords, useRecording } from "../../data/useRecording";
import { useSharing } from "../../data/useSharing";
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
  const camera = useCamera(video);
  const isOn = camera.status === "on";
  const recorder = useRecording(video, rotation);
  const recording = recorder.state;
  const [isStarting, setStarting] = useState(false);
  const sharing = useSharing(video, rotation, isOn);
  const [problem, setProblem] = useState<string>();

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
  const picture = () =>
    run(async (element) => {
      const taken = recorder.mark();
      onPicture(await takePicture(element), taken);
    });
  const close = () => {
    recorder.stop();
    camera.stop();
  };

  const trouble = problem ?? recorder.problem ?? sharing.problem;
  if (!cameraPossible()) return <p className="small">The camera needs an address with https.</p>;
  return (
    <div className="lab-camera">
      <video ref={video} className={isOn ? undefined : "lab-camera-off"} aria-hidden={!isOn} muted playsInline aria-label="Camera" />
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
            {canKeep && (sharing.isOn
              ? <Button onClick={sharing.stop}>Stop sharing</Button>
              : <Button busy={sharing.isStarting} onClick={() => void sharing.start()}>Share picture</Button>)}
            <Button look="quiet" onClick={close}>Close camera</Button>
          </>
        ) : <Button busy={camera.status === "starting"} onClick={() => void camera.start()}>Open camera</Button>}
      </div>
      {recording && <Progress recording={recording} />}
      {sharing.isOn && <p className="small">The present picture is kept in {FOLDER}/latest.json</p>}
      {trouble && <Note kind="bad">{trouble}</Note>}
      {isOn && canKeep && !recordingType() && <p className="small">{NOT_HERE}</p>}
      {isOn && !canKeep && <p className="small">To record, make the private folder {FOLDER} on the computer with the scanner, with the rights 700.</p>}
    </div>
  );
}

function Progress({ recording }: { recording: RecordingState }) {
  return <p className="small"><b>{recording.isEnding ? "Saving" : "Recording"}</b> {recordingWords(recording)}</p>;
}
