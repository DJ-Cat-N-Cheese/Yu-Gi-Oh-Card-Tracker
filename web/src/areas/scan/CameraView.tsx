import { type ReactNode, type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";

import type { Library } from "../../data/library";
import { recordingWords } from "../../data/useRecording";
import { Button, IconButton } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import type { Rotation } from "./capture";
import { GUIDE, type Outline } from "./follow";
import { onPlane, placeInView, type Plane } from "./frames";
import { SOUND } from "./icons";
import { ItemPrinting, ItemProduct, ItemThumb, Place } from "./ItemRow";
import { nameOrState } from "./list";
import { NotFromHere } from "./ProductPanel";
import type { Camera } from "../../ui/useCamera";
import type { Scanner } from "./useScanner";

interface CameraViewProps {
  scanner: Scanner;
  video: RefObject<HTMLVideoElement | null>;
  library: Library | undefined;
  rotation: Rotation;
  sound: boolean;
  onSound: (on: boolean) => void;
  onSettings: () => void;
}

/** The camera picture with one line that says what to do, the frame around the card, and the card that was just read. */
export function CameraView({ scanner, video, library, rotation, sound, onSound, onSettings }: CameraViewProps) {
  const { camera, line, latest, plane, recording, sharing } = scanner;
  const on = camera.status !== "off";
  const isTall = plane ? plane.height > plane.width : rotation % 180 !== 0;
  return (
    <section className={isTall ? "scan-view scan-view--tall" : "scan-view"} aria-label="Camera">
      <PictureOnPlane plane={plane} rotation={rotation} video={video}>{plane && <Frame scanner={scanner} plane={plane} />}</PictureOnPlane>
      {!on && <StartView scanner={scanner} />}
      {on && (
        <>
          <div className="scan-top">
            <div className="scan-top-text">
              <p className="scan-line" role="status">
                <i className={`scan-dot scan-dot--${line.tone}`} aria-hidden="true" />
                <span>{line.text}</span>
              </p>
              {scanner.hint && <p className="scan-line" role="status"><i className="scan-dot scan-dot--warn" aria-hidden="true" /><span>{scanner.hint}</span></p>}
              {recording.state && <p className="scan-line"><i className="scan-dot scan-dot--bad" aria-hidden="true" /><span>{recording.state.isEnding ? "Saving" : "Recording"} {recordingWords(recording.state)}</span></p>}
              {sharing.isOn && <p className="scan-line"><i className="scan-dot scan-dot--bad" aria-hidden="true" /><span>Sharing the picture</span><Button small onClick={sharing.stop}>Stop sharing</Button></p>}
              {line.action && <Button small onClick={() => scanner.act(line.action!.does)}>{line.action.label}</Button>}
            </div>
          </div>
          {(camera.status === "blocked" || camera.status === "unavailable" || camera.status === "none" || camera.status === "gone") && <CameraHelp scanner={scanner} />}
          {latest && (
            <div className="scan-latest" key={latest.id}>
              <ItemThumb item={latest} />
              <span className="txt">
                <b>{nameOrState(latest)}</b>
                <ItemPrinting item={latest} library={library} />
                {latest.product ? <ItemProduct item={latest} /> : latest.position && <Place storage={latest.storage} position={latest.position} />}
              </span>
              <NotFromHere item={latest} />
              {latest.state === "reading" ? <span className="spin" aria-hidden="true" /> : (
                <span className={latest.state === "needs_review" ? "scan-asks" : "scan-good"}><Icon name={latest.state !== "needs_review" ? "check" : "warning"} /></span>
              )}
            </div>
          )}
        </>
      )}
      <span className="scan-top-end">
        <IconButton icon={sound ? SOUND.on : SOUND.off} look="quiet" label="Sound" aria-pressed={sound} onClick={() => onSound(!sound)} />
        <IconButton icon="system" label="Scan settings" onClick={onSettings} />
      </span>
    </section>
  );
}

function StartView({ scanner }: { scanner: Scanner }) {
  return (
    <div className="scan-start">
      <Button look="main" onClick={() => void scanner.start()}><Icon name="camera" />Start scanning</Button>
      <PictureButton scanner={scanner} look="quiet" />
    </div>
  );
}

/** Opens the camera of the phone, or a choice of files. Works without https. */
export function PictureButton({ scanner, look, wide }: { scanner: Scanner; look?: "main" | "quiet"; wide?: boolean }) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <Button {...(look && { look })} {...(wide && { wide })} busy={scanner.sendingFiles} onClick={() => input.current?.click()}><Icon name="camera" />Scan from a picture</Button>
      <input
        ref={input} type="file" accept="image/*" multiple hidden aria-label="Pictures of cards"
        onChange={(event) => {
          const files = [...(event.target.files ?? [])];
          event.target.value = "";
          if (files.length > 0) void scanner.sendFiles(files);
        }}
      />
    </>
  );
}

function CameraHelp({ scanner }: { scanner: Scanner }) {
  return (
    <div className="scan-help">
      {scanner.camera.status === "blocked" && <p>Allow the camera for this address in the browser: the sign beside the address, then “Camera”. On a phone also in its settings, under the browser.</p>}
      {scanner.camera.status === "unavailable" && <p>Try HTTPS or localhost if the app runs on this device, or scan from a picture.</p>}
      <PictureButton scanner={scanner} look="quiet" />
    </div>
  );
}

/** The whole picture, upright: nothing of it is cut off. */
function PictureOnPlane({ plane, rotation, video, children }: { plane: Plane | undefined; rotation: Rotation; video: CameraViewProps["video"]; children: ReactNode }) {
  const view = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const element = view.current!;
    const observer = new ResizeObserver(() => setSize({ width: element.clientWidth, height: element.clientHeight }));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const place = plane && placeInView(plane, size.width, size.height);
  const [width, height] = plane && place ? [plane.width * place.scale, plane.height * place.scale] : [size.width, size.height];
  const sideways = rotation % 180 !== 0;
  return (
    <div className="scan-picture" ref={view}>
      <div className="scan-plane" style={{ left: place?.left ?? 0, top: place?.top ?? 0, width, height }}>
        {/* oxlint-disable-next-line jsx-a11y/media-has-caption -- the camera of this device, without sound */}
        <video
          ref={video} muted playsInline
          style={{ width: sideways ? height : width, height: sideways ? width : height, transform: `translate(-50%, -50%) rotate(${rotation}deg)` }}
        />
        {children}
      </div>
    </div>
  );
}

/** Follows the card without a new drawing of the page. Lights up once for every card. */
function Frame({ scanner: { flash, onOutline, camera }, plane }: { scanner: Scanner; plane: Plane }) {
  const shape = useRef<SVGPolygonElement>(null);
  useEffect(() => onOutline((outline) => shape.current?.setAttribute("points", pointsOf(plane, outline))), [onOutline, plane]);
  if (camera.status !== "on") return null;
  return (
    <svg className="scan-frame" viewBox={`0 0 ${plane.width} ${plane.height}`} aria-hidden="true">
      <polygon key={flash?.id ?? 0} ref={shape} className={flash ? `scan-frame--${flash.kind}` : ""} points={pointsOf(plane, GUIDE)} />
    </svg>
  );
}

const pointsOf = (plane: Plane, outline: Outline): string => outline.map((corner) => onPlane(plane, corner).map(Math.round).join(",")).join(" ");

/** Which camera, for the settings. */
export const cameraName = ({ devices, device }: Camera): string => devices.find(({ id }) => id === device)?.name ?? "Camera";
