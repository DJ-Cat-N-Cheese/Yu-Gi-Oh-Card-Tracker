import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { recordingType } from "../../data/recorder";
import { labQuery, type ScanSession } from "../../data/scan";
import type { Recording } from "../../data/useRecording";
import { Button } from "../../ui/Button";
import { Select, Switch, TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { Note } from "../../ui/Note";
import { Segmented } from "../../ui/Segmented";
import { useField } from "../../ui/useField";
import { PictureButton } from "./CameraView";
import type { Settings, SettingsChange } from "./data";
import { canVibrate } from "../../ui/signals";
import type { Scanner } from "./useScanner";

const TURNS = (["0", "90", "180", "270"] as const).map((value) => ({ value, label: `${value}°` }));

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
      <Switch label={<Words title="Stack" hint="Cards are placed on top of each other" />} checked={settings.stack_mode} onChange={({ target }) => onChange({ stack_mode: target.checked })} />
      <Switch label="Sound" checked={settings.sound} onChange={({ target }) => onChange({ sound: target.checked })} />
      {canVibrate() && <Switch label="Vibration" checked={settings.vibration} onChange={({ target }) => onChange({ vibration: target.checked })} />}
      <Switch label="Keep a picture of each card" checked={settings.keep_card_pictures} onChange={({ target }) => onChange({ keep_card_pictures: target.checked })} />
      <Switch label={<Words title="Keep whole camera pictures" hint="Shows your table too, also in backups" />} checked={settings.keep_camera_pictures} onChange={({ target }) => onChange({ keep_camera_pictures: target.checked })} />
      {camera.status !== "off" && <Button onClick={camera.stop}><Icon name="camera" />Switch the camera off</Button>}
      <Diagnostics session={session} scanner={scanner} />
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
          <Count key={`page ${slot.page}`} label="Page" value={slot.page} most={10_000} onChange={(page) => onChange({ auto_slot: { page } })} />
          <Count key={`slot ${slot.slot}`} label="Slot" value={slot.slot} most={slot.slots_per_page} onChange={(next) => onChange({ auto_slot: { slot: next } })} />
          <Count key={`size ${slot.slots_per_page}`} label="Slots a page" value={slot.slots_per_page} most={100} onChange={(size) => onChange({ auto_slot: { slots_per_page: size, ...(slot.slot > size && { slot: 1 }) } })} />
        </div>
      )}
    </>
  );
}

function Count({ label, value, most, onChange }: { label: string; value: number; most: number; onChange: (value: number) => void }) {
  const field = useField(`${value}`, (text) => (/^\d+$/.test(text.trim()) && Number(text) >= 1 && Number(text) <= most ? undefined : `Enter 1 to ${most}`));
  const { onBlur, ...props } = field.props;
  return (
    <TextField
      label={label} inputMode="numeric" autoComplete="off" {...props}
      onBlur={() => {
        onBlur();
        if (field.problem === undefined && Number(field.value) !== value) onChange(Number(field.value));
      }}
    />
  );
}

const ENGINE: Record<ScanSession["engine"]["status"], string> = { stopped: "starts with the first card", starting: "starting", ready: "ready", unavailable: "not working" };

/** What works and what does not, for the times when something does not. */
function Diagnostics({ session: { engine, counts }, scanner: { camera, recording } }: { session: ScanSession; scanner: Scanner }) {
  const { width, height, frameRate } = camera.details ?? {};
  const facts: [string, string][] = [
    ["Recognition", engine.message ?? ENGINE[engine.status]],
    ["Text reader", engine.reader ?? "not started"],
    ["Waiting to be read", `${counts.waiting_pictures}`],
    ["Not readable", `${counts.unread_pictures}`],
    ["Camera", width && height ? `${width} × ${height}${frameRate ? `, ${Math.round(frameRate)} pictures a second` : ""}` : "off"],
  ];
  return (
    <Fold title={<>Diagnostics <small>{ENGINE[engine.status]}</small></>}>
      {camera.status === "on" && <RecordForTests recording={recording} />}
      <dl className="scan-facts">{facts.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    </Fold>
  );
}

/** Video and every picture with what became of it, for the scanner tests. Only where the scan lab has its private folder. */
function RecordForTests({ recording }: { recording: Recording }) {
  const { data } = useQuery(labQuery);
  if (!data?.camera || !recordingType()) return null;
  return (
    <>
      {recording.state
        ? <Button small busy={recording.state.isEnding} onClick={recording.stop}>Stop recording</Button>
        : <Button small busy={recording.isStarting} onClick={() => void recording.start()}>Record for the scanner tests</Button>}
      {recording.problem && <Note kind="bad">{recording.problem}</Note>}
    </>
  );
}
