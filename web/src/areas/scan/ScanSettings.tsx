import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";

import { NOT_HERE, recordingType } from "../../data/recorder";
import { labQuery, type ScanSession } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { Select, Switch, TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { Note } from "../../ui/Note";
import { Segmented } from "../../ui/Segmented";
import { useField } from "../../ui/useField";
import { PictureButton } from "./CameraView";
import type { Settings, SettingsChange } from "./data";
import { PictureList } from "./Pictures";
import { SecondLook } from "./SecondLook";
import { canVibrate } from "../../ui/signals";
import type { Scanner } from "./useScanner";

const TURNS = (["0", "90", "180", "270"] as const).map((value) => ({ value, label: `${value}°` }));

const RESULT_MS = [0, 1000, 2500, 5000, 10_000];

interface ScanSettingsProps {
  session: ScanSession;
  scanner: Scanner;
  onChange: (change: SettingsChange) => void;
}

/** All about camera and signals, in one place. */
export function ScanSettings({ session, scanner, onChange }: ScanSettingsProps) {
  const { camera } = scanner;
  const { settings } = session;
  return (
    <div className="scan-form">
      {camera.devices.length > 1 && (
        <Select label="Camera" value={camera.device} onChange={({ target }) => void scanner.start(target.value)}>
          {camera.devices.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
        </Select>
      )}
      <Part title="Turn the picture">
        <Segmented label="Turn the picture" value={`${settings.rotation}` as (typeof TURNS)[number]["value"]} options={TURNS} onChange={(value) => onChange({ rotation: Number(value) as Settings["rotation"] })} />
      </Part>
      <PictureButton scanner={scanner} wide />
      <Switch label={<Words title="Hands-free" hint="Takes the picture when a card lies still" />} checked={settings.hands_free} onChange={({ target }) => onChange({ hands_free: target.checked })} />
      <Switch label="Sound" checked={settings.sound} onChange={({ target }) => onChange({ sound: target.checked })} />
      {canVibrate() && <Switch label="Vibration" checked={settings.vibration} onChange={({ target }) => onChange({ vibration: target.checked })} />}
      <Select label="Show the result for" value={settings.result_ms} onChange={({ target }) => onChange({ result_ms: Number(target.value) })}>
        {[...new Set([...RESULT_MS, settings.result_ms])].toSorted((a, b) => a - b).map((ms) => <option key={ms} value={ms}>{ms === 0 ? "Do not show" : ms === 1000 ? "1 second" : `${ms / 1000} seconds`}</option>)}
      </Select>
      <Switch label="Keep a picture of each card" checked={settings.keep_card_pictures} onChange={({ target }) => onChange({ keep_card_pictures: target.checked })} />
      <Switch label={<Words title="Keep whole camera pictures" hint="Shows your table too, also in backups" />} checked={settings.keep_camera_pictures} onChange={({ target }) => onChange({ keep_camera_pictures: target.checked })} />
      <SecondLook settings={settings} />
      {camera.status !== "off" && <Button onClick={camera.stop}><Icon name="camera" />Switch the camera off</Button>}
      <Diagnostics session={session} scanner={scanner} onChange={onChange} />
    </div>
  );
}

const Words = ({ title, hint }: { title: string; hint: string }) => <>{title}<small>{hint}</small></>;

function Part({ title, children }: { title: string; children: ReactNode }) {
  return <div className="scan-part"><b aria-hidden="true">{title}</b>{children}</div>;
}

/** Page and slot count on with every card. */
export function NextSlot({ slot, onChange }: { slot: Settings["auto_slot"]; onChange: ScanSettingsProps["onChange"] }) {
  return (
    <>
      <Switch
        label={<Words title="Fill the next free slot" hint="Every card gets a page and a slot" />}
        checked={slot.enabled}
        onChange={({ target }) => onChange({ auto_slot: { enabled: target.checked } })}
      />
      {slot.enabled && (
        <div className="scan-slots">
          <Place slot={slot} onChange={onChange} />
          <Count label="Slots a page" value={slot.slots_per_page} most={100} onChange={(size) => size !== slot.slots_per_page && onChange({ auto_slot: { slots_per_page: size, ...(slot.slot > size && { slot: 1 }) } })} />
        </div>
      )}
    </>
  );
}

/**
 * Page and slot are one place. They are saved together when neither field is being used any more: a page saved by itself
 * with the old slot would go on to the next page if that slot is taken there.
 */
function Place({ slot, onChange }: { slot: Settings["auto_slot"]; onChange: ScanSettingsProps["onChange"] }) {
  const typed = useRef<{ page?: number; slot?: number }>({});
  const save = () => {
    const { page = slot.page, slot: next = slot.slot } = typed.current;
    typed.current = {};
    if (page !== slot.page || next !== slot.slot) onChange({ auto_slot: { page, slot: next } });
  };
  // Escape and Back close the window while a field is still being used: then no field is left, it just goes.
  const atTheEnd = useRef(save);
  useEffect(() => {
    atTheEnd.current = save;
  });
  useEffect(() => () => atTheEnd.current(), []);
  return (
    <div
      className="scan-place"
      onBlur={({ currentTarget, relatedTarget }) => {
        if (!currentTarget.contains(relatedTarget)) save();
      }}
    >
      <Count label="Page" value={slot.page} most={10_000} onType={(page) => (typed.current.page = page)} />
      <Count label="Slot" value={slot.slot} most={slot.slots_per_page} onType={(next) => (typed.current.slot = next)} />
    </div>
  );
}

/** Shows `value`, also when it changes, but never replaces what somebody is typing. */
function Count({ label, value, most, onChange, onType }: {
  label: string;
  value: number;
  most: number;
  /** When the field is left. */
  onChange?: (value: number) => void;
  /** With every change; `undefined` while it is no number that goes. */
  onType?: (value: number | undefined) => void;
}) {
  const wrong = (text: string) => (/^\d+$/.test(text.trim()) && Number(text) >= 1 && Number(text) <= most ? undefined : `Enter 1 to ${most}`);
  const field = useField(`${value}`, wrong);
  const [shown, setShown] = useState(value);
  const [isTyping, setTyping] = useState(false);
  if (shown !== value && !isTyping) {
    setShown(value);
    field.set(`${value}`);
  }
  return (
    <TextField
      label={label} inputMode="numeric" autoComplete="off" {...field.props}
      onChange={(event) => {
        setTyping(true);
        field.props.onChange(event);
        const { value: text } = event.target;
        onType?.(wrong(text) ? undefined : Number(text));
      }}
      onBlur={() => {
        field.props.onBlur();
        setTyping(false);
        if (isTyping && field.problem === undefined) onChange?.(Number(field.value));
      }}
    />
  );
}

const ENGINE: Record<ScanSession["engine"]["status"], string> = { stopped: "starts with the first card", starting: "starting", ready: "ready", unavailable: "not working" };

/** What works and what does not, for the times when something does not, and what the scanner tests need. */
function Diagnostics({ session: { engine, counts, pictures, settings }, scanner, onChange }: ScanSettingsProps) {
  const { camera } = scanner;
  const { width, height, frameRate } = camera.details ?? {};
  // On a Mac only: where docTR is the usual reader, nothing waits for a better one.
  const isWeaker = engine.readers.includes("accurate") && (settings.reader === "fast" || settings.reader === "doctr");
  const waiting = pictures.filter(({ state }) => state === "waiting");
  const facts: [string, string][] = [
    ["Recognition", engine.message ?? ENGINE[engine.status]],
    ["Text reader", engine.reader ?? "not started"],
    ["Waiting to be read", `${counts.waiting_pictures}`],
    ["Not readable", `${counts.unread_pictures}`],
    ["Camera", width && height ? `${width} × ${height}${frameRate ? `, ${Math.round(frameRate)} pictures a second` : ""}` : "off"],
  ];
  return (
    <Fold title={<>Diagnostics <small>{ENGINE[engine.status]}</small></>}>
      <div className="scan-form">
        <dl className="scan-facts">{facts.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
        <Switch label={<Words title="Pause reading" hint="Pictures are taken, but wait" />} checked={settings.reading_paused} onChange={({ target }) => onChange({ reading_paused: target.checked })} />
        {waiting.length > 0 && <PictureList pictures={waiting} />}
        {engine.readers.length > 0 && (
          <Select label="Read text with" hint={isWeaker ? "Old scans that are not certain wait until you choose Automatic again." : undefined} value={settings.reader} onChange={({ target }) => onChange({ reader: target.value as Settings["reader"] })}>
            {(["automatic", ...engine.readers] as const).map((reader) => <option key={reader} value={reader}>{READERS[reader]}</option>)}
          </Select>
        )}
        <ForTests scanner={scanner} />
      </div>
    </Fold>
  );
}
const READERS: Record<Settings["reader"], string> = { automatic: "Automatic", accurate: "Accurate", fast: "Fast", doctr: "docTR" };

/** Video, pictures and what became of them, for the scanner tests. The camera only where the scan lab has its private folder. */
function ForTests({ scanner: { camera, recording, sharing } }: { scanner: Scanner }) {
  const { data } = useQuery(labQuery);
  const canKeep = data?.camera === true && camera.status === "on";
  const problem = recording.problem ?? sharing.problem;
  return (
    <>
      <div className="scan-tests">
        {canKeep && recordingType() && (recording.state
          ? <Button small busy={recording.state.isEnding} onClick={recording.stop}>Stop recording</Button>
          : <Button small busy={recording.isStarting} onClick={() => void recording.start()}>Record</Button>)}
        {canKeep && (sharing.isOn
          ? <Button small onClick={sharing.stop}>Stop sharing</Button>
          : <Button small busy={sharing.isStarting} onClick={() => void sharing.start()}>Share picture</Button>)}
        <ButtonLink small look="quiet" to="/scan/lab">Open scan lab</ButtonLink>
      </div>
      {canKeep && !recordingType() && <p className="small">{NOT_HERE}</p>}
      {problem && <Note kind="bad">{problem}</Note>}
    </>
  );
}
