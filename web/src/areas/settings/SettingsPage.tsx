import "./settings.css";

import type { ReactNode } from "react";

import { Fold } from "../../ui/Fold";
import { Link } from "../../ui/Link";
import { Page } from "../../ui/Page";
import { useSession } from "../../data/session";
import { useAddress } from "../../ui/useAddress";
import { useMedia } from "../../ui/useMedia";
import { About } from "./About";
import { Account } from "./Account";
import { Backup } from "./Backup";
import { General } from "./General";
import { Keys } from "./Keys";
import { OldLogs } from "./OldLogs";
import { Performance } from "./Performance";
import { Users } from "./Users";
import { SampleCollection } from "./SampleCollection";

interface Part {
  id: string;
  title: string;
  hint: string;
  content: ReactNode;
}
const ALL_PARTS: Part[] = [
  { id: "general", title: "General", hint: "language of card texts", content: <General /> },
  { id: "account", title: "Account", hint: "name, password, devices", content: <Account /> },
  { id: "keys", title: "Assistants and API", hint: "keys", content: <Keys /> },
  { id: "backup", title: "Backup", hint: "download, restore", content: <Backup /> },
  { id: "data", title: "Data", hint: "sample cards, old change logs", content: <><SampleCollection /><OldLogs /></> },
  { id: "performance", title: "Performance", hint: "Low Memory mode", content: <Performance /> },
  { id: "users", title: "Users", hint: "people, invitations, sign-up", content: <Users /> },
  { id: "about", title: "About", hint: "version, documentation", content: <About /> },
];

/** The open part stands in the address. On a small screen the parts fold open below each other. */
// Multi-user: what a standard user sees; the rest administers the server.
const OWN_PARTS = new Set(["account", "keys", "about"]);

export function Component() {
  const role = useSession().data?.role;
  const PARTS = ALL_PARTS.filter(({ id }) => role === "admin" || OWN_PARTS.has(id));
  const wanted = useAddress()[0].get("tab");
  const isWide = useMedia("(min-width: 900px)");
  const part = PARTS.find(({ id }) => id === wanted);
  if (!isWide) {
    return (
      <Page title="Settings">
        <div className="settings-folds">
          {PARTS.map(({ id, title, hint, content }) => (
            <Fold key={id} open={id === part?.id} title={<><h2>{title}</h2><small>{hint}</small></>}><div className="settings-part">{content}</div></Fold>
          ))}
        </div>
      </Page>
    );
  }
  const { id: open, title, content } = part ?? PARTS[0]!;
  return (
    <Page title="Settings">
      <div className="settings">
        <nav aria-label="Settings">
          {PARTS.map((one) => <Link key={one.id} to={`/settings?tab=${one.id}`} aria-current={one.id === open ? "page" : undefined}>{one.title}</Link>)}
        </nav>
        <section key={open} className="settings-part" aria-labelledby="settings-title">
          <h2 id="settings-title">{title}</h2>
          {content}
        </section>
      </div>
    </Page>
  );
}
