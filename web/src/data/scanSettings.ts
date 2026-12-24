import type { components } from "../api/schema";

type Schemas = components["schemas"];
type Session = Schemas["ScanSessionOut"];
export type Settings = Session["settings"];
export type SettingsChange = Schemas["ScanSessionChange"];

/** Choices the server has not answered yet, the oldest first. They stay on top of everything that comes from it meanwhile. */
let waiting: readonly SettingsChange[] = [];
/** What the server had last, for when it refuses a choice and cannot be asked. */
let confirmed: Pick<Session, "settings" | "target"> | undefined;

/** A choice was made: what the page shows now. `shown` is what it showed before. */
export function chosen(shown: Session | undefined, change: SettingsChange): Session | undefined {
  if (waiting.length === 0) confirmed = shown;
  waiting = [...waiting, change];
  return shown && withChange(shown, change);
}

/** The choice was saved or refused. */
export function noLongerWaiting(change: SettingsChange): void {
  waiting = waiting.filter((one) => one !== change);
}

/** What the server says, with the choices on top that it does not know yet. */
export function withWaiting(session: Session): Session {
  confirmed = session;
  return waiting.reduce(withChange, session);
}

/** After a refusal: what the server had last, with the choices on top that still wait. */
export const withoutRefused = (shown: Session): Session => (confirmed ? withWaiting({ ...shown, settings: confirmed.settings, target: confirmed.target }) : shown);

function withChange(session: Session, change: SettingsChange): Session {
  const { collection } = change;
  return { ...session, settings: changed(session.settings, change), ...(collection && { target: { ...session.target, collection, gone: null } }) };
}

export function changed(settings: Settings, { defaults, same_for_all, auto_slot, ...plain }: SettingsChange): Settings {
  const given = Object.fromEntries(Object.entries(plain).filter(([name, value]) => value !== undefined && (value !== null || name === "collection")));
  return {
    ...settings,
    ...given,
    defaults: { ...settings.defaults, ...(defaults as Partial<Settings["defaults"]>) },
    same_for_all: { ...settings.same_for_all, ...(same_for_all as Partial<Settings["same_for_all"]>) },
    auto_slot: { ...settings.auto_slot, ...(auto_slot as Partial<Settings["auto_slot"]>) },
  };
}
