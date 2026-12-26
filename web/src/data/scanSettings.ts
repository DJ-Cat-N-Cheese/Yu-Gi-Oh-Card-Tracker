import type { components } from "../api/schema";

type Schemas = components["schemas"];
type Session = Schemas["ScanSessionOut"];
export type Settings = Session["settings"];
export type SettingsChange = Schemas["ScanSessionChange"];

/** Choices the server has not answered yet, the oldest first. They stay on top of everything that comes from it meanwhile. */
let waiting: readonly SettingsChange[] = [];
/** What the server had last, for when it refuses a choice and cannot be asked. */
let confirmed: Session | undefined;
/** The highest `revision` that counts, and after how many answers it came. */
let newest = { revision: 0, at: 0 };
let answers = 0;

/** Right before the server is asked for the session: `withWaiting` wants it with the answer. */
export const asking = (): number => answers;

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

/**
 * What the server says, with the choices on top that it does not know yet. An answer that a newer one has overtaken does
 * not count. But if the server was asked after that one and still says a smaller revision, its session is another one now,
 * for example from a backup.
 */
export function withWaiting(session: Session, asked: number): Session {
  const isOvertaken = confirmed !== undefined && session.revision < newest.revision && newest.at > asked;
  if (!isOvertaken) {
    confirmed = session;
    newest = { revision: session.revision, at: ++answers };
  }
  return onTop(isOvertaken ? confirmed! : session);
}
const onTop = (session: Session): Session => waiting.reduce(withChange, session);

/** After a refusal: what the server had last, with the choices on top that still wait. */
export const withoutRefused = (shown: Session): Session => (confirmed ? onTop({ ...shown, settings: confirmed.settings, target: confirmed.target }) : shown);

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
