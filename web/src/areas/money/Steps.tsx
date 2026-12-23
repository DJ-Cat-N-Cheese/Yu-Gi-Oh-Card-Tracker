import { today } from "../../data/money";
import type { EntryDetail } from "./data";
import { dayWords, daysBetween, some, stepsOf } from "./words";

/** The way of an order: ordered, paid, sent, arrived. What nobody knows is said, never guessed. */
export function Steps({ entry }: { entry: EntryDetail }) {
  const moments = entry.moments;
  if (!moments) return null;
  const steps = stepsOf(entry);
  const { days_until_sent: until, days_in_transit: transit, tracking } = moments;
  const travels = moments.sent !== null && moments.arrived === null && entry.on_the_way > 0;
  const words = [
    until !== null && { key: "sent", text: <>Sent after <b>{some(until, "day")}</b></> },
    transit !== null && { key: "transit", text: <><b>{some(transit, "day")}</b> in transit</> },
    travels && { key: "way", text: <>on the way for <b>{some(Math.max(0, daysBetween(moments.sent!, today())), "day")}</b></> },
    tracking && { key: "tracking", text: <>tracking <b>{tracking}</b></> },
  ].filter((one) => one !== false && one !== null && one !== "");
  return (
    <div className="money-way">
      <ol className="money-steps" aria-label="Way of this order">
        {steps.map(({ label, at, words: missing }, index) => (
          <li key={label} className={[!at && "money-step--open", !steps[index + 1]?.at && "money-step--last"].filter(Boolean).join(" ") || undefined}>
            {label}<b>{at ? dayWords(at) : missing}</b>{at?.includes("T") && <small>{at.slice(11, 16)}</small>}
          </li>
        ))}
      </ol>
      {words.length > 0 && <p className="small">{words.map(({ key, text }, index) => <span key={key}>{index > 0 && ", "}{text}</span>)}</p>}
      {moments.arrived !== null && entry.on_the_way > 0 && <p className="small"><span className="money-look">{some(entry.on_the_way, "copy is", "copies are")} still marked as on the way.</span> Press Arrived to take {entry.on_the_way === 1 ? "it" : "them"} in.</p>}
    </div>
  );
}
