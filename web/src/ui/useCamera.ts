import { type RefObject, useCallback, useEffect, useRef, useState } from "react";

/** blocked: not allowed. unavailable: no browser camera API. none: there is no camera. gone: it was unplugged or cannot be opened. */
export type CameraStatus = "off" | "starting" | "on" | "blocked" | "unavailable" | "none" | "gone";

const CHOSEN = "openyugi.camera"; // of this device, so it is kept in this browser

const ASLEEP_MS = 90_000; // no timer ran for so long: a hidden page still gets one every minute

export interface Camera {
  status: CameraStatus;
  devices: { id: string; name: string }[];
  /** The one that runs. */
  device: string | undefined;
  /** Width, height and pictures a second, for the diagnostics. */
  details: MediaTrackSettings | undefined;
  start: (device?: string) => Promise<boolean>;
  stop: () => void;
}

/** Request the camera only after a person presses Start. The browser decides whether it is allowed. */
export async function openBrowserCamera(which: MediaTrackConstraints): Promise<MediaStream> {
  const devices = navigator.mediaDevices;
  if (typeof devices?.getUserMedia !== "function") throw new DOMException("The browser has no camera API for this address", "NotSupportedError");
  return devices.getUserMedia({ video: { width: { ideal: 1920 }, height: { ideal: 1080 }, ...which } });
}

const canFollow = (kinds: string[] | undefined) => kinds?.includes("continuous");

/**
 * Asks the camera to measure light and focus at one place, 0 to 1 across the picture as the camera gives it, not over
 * all of it: a mirrored lamp would leave the small print black. Few browsers can; the others stay as they are.
 */
export async function aimCamera(video: HTMLVideoElement, x: number, y: number): Promise<boolean> {
  const [track] = video.srcObject instanceof MediaStream ? video.srcObject.getVideoTracks() : [];
  const can = navigator.mediaDevices.getSupportedConstraints() as Record<string, boolean>;
  if (!track || !can.pointsOfInterest) return false;
  const modes = (track.getCapabilities?.() ?? {}) as { exposureMode?: string[]; focusMode?: string[] };
  const wanted = {
    pointsOfInterest: [{ x, y }],
    ...(canFollow(modes.exposureMode) && { exposureMode: "continuous" }),
    ...(canFollow(modes.focusMode) && { focusMode: "continuous" }),
  };
  return track.applyConstraints({ advanced: [wanted as MediaTrackConstraintSet] }).then(() => true, () => false);
}

const PROBLEMS: Record<string, CameraStatus> = { NotAllowedError: "blocked", SecurityError: "blocked", NotSupportedError: "unavailable", NotFoundError: "none", OverconstrainedError: "none" };

export function useCamera(video: RefObject<HTMLVideoElement | null>): Camera {
  const [state, setState] = useState<Pick<Camera, "status" | "devices" | "device" | "details">>({ status: "off", devices: [], device: undefined, details: undefined });
  const stream = useRef<MediaStream>(undefined);
  /** Rises with every start and stop: an answer that comes too late must not switch the camera on again. */
  const turn = useRef(0);

  const release = useCallback(() => {
    turn.current++;
    stream.current?.getTracks().forEach((track) => track.stop());
    stream.current = undefined;
    if (video.current) video.current.srcObject = null;
  }, [video]);

  const stop = useCallback(() => {
    release();
    setState((old) => ({ ...old, status: "off", details: undefined }));
  }, [release]);

  /** Unplugged, taken by another program, or the device slept. Only a press switches it on again. */
  const lost = useCallback(() => {
    release();
    setState((old) => ({ ...old, status: "gone", details: undefined }));
  }, [release]);

  const start = useCallback(async (wanted?: string) => {
    release();
    const mine = turn.current;
    setState((old) => ({ ...old, status: "starting" }));
    if (wanted) localStorage.setItem(CHOSEN, wanted);
    const chosen = wanted ?? localStorage.getItem(CHOSEN);
    try {
      const back = { facingMode: { ideal: "environment" } };
      // The camera chosen last may be unplugged: then any other.
      const found = await (chosen ? openBrowserCamera({ deviceId: { exact: chosen } }).catch((error: DOMException) => (error.name === "NotAllowedError" || error.name === "SecurityError" || error.name === "NotSupportedError" ? Promise.reject(error) : openBrowserCamera(back))) : openBrowserCamera(back));
      if (mine !== turn.current || !video.current) {
        found.getTracks().forEach((track) => track.stop());
        return false;
      }
      stream.current = found;
      video.current.srcObject = found;
      await video.current.play();
      const [track] = found.getVideoTracks();
      for (const over of ["ended", "mute"]) track!.addEventListener(over, () => stream.current === found && lost());
      const cameras = (await navigator.mediaDevices.enumerateDevices()).filter(({ kind }) => kind === "videoinput");
      if (mine !== turn.current) return false;
      const details = track!.getSettings();
      setState({
        status: "on", device: details.deviceId, details,
        devices: cameras.map(({ deviceId, label }, index) => ({ id: deviceId, name: label || `Camera ${index + 1}` })),
      });
      return true;
    } catch (error) {
      if (mine !== turn.current) return false;
      release(); // the browser may have given the camera and refused to play its picture
      setState((old) => ({ ...old, status: PROBLEMS[(error as DOMException).name] ?? "gone", details: undefined }));
      return false;
    }
  }, [lost, release, video]);

  const { status } = state;
  useEffect(() => {
    if (status !== "on") return;
    let last = Date.now();
    const timer = setInterval(() => {
      if (Date.now() - last > ASLEEP_MS) lost();
      last = Date.now();
    }, 5000);
    return () => clearInterval(timer);
  }, [lost, status]);
  useEffect(() => release, [release]);

  return { ...state, start, stop };
}
