import { useQueryClient } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { money } from "../../data/money";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { Away } from "../../ui/Away";
import { printingWords, type Schemas } from "./queries";

type Stated = Schemas["StatedLink"] | null;

const state = (item: string, stated: Stated, once?: Record<"Idempotency-Key", string>) =>
  stated && (stated.cardmarket || stated.tcgplayer)
    ? take(api.PUT("/api/v1/prices/links", {
      body: { item, cardmarket_product: stated.cardmarket ?? null, tcgplayer_product: stated.tcgplayer ?? null, source: stated.source ?? "manual", source_url: stated.url ?? null, note: stated.note ?? null },
      headers: once,
    }))
    : take(api.DELETE("/api/v1/prices/links", { params: { query: { item } }, headers: once }));

type Candidate = Schemas["LinkCandidate"];

/** What keeping a version means for the rest of its set. */
function keptWords({ settles }: Candidate, all: Candidate[]): string {
  if (settles) return `Version kept, also for ${settles} other ${settles === 1 ? "card" : "cards"} of this set. The prices follow later`;
  if (all.some((one) => one.settles)) return "Version kept for this card only, until another card of the set agrees. The price follows later";
  return "Version kept. The price follows later";
}

interface Choice {
  item: string;
  stated: Stated;
  before: Stated;
  said: string;
}

/** Keeps the version that somebody chose, or forgets it. */
function useKeepVersion(onDone: () => void) {
  const client = useQueryClient();
  const takeBack = async (item: string, before: Stated) => {
    try {
      await state(item, before);
      say("Undone");
    } catch {
      say("Not undone. Try it again on the page of the card.", { bad: true });
    }
    void client.invalidateQueries({ queryKey: ["app"] });
  };
  return useChange({
    send: ({ item, stated }: Choice, once) => state(item, stated, once),
    refreshes: ["app"],
    onSaved: (_, { item, before, said }) => {
      say(said, { undo: () => void takeBack(item, before) });
      onDone();
    },
  });
}

interface VersionsProps {
  library: Library;
  printing: number;
  link: Schemas["ProductLink"] | undefined;
  open: boolean;
  onClose: () => void;
}

/** All products that this printing may be, to look at and to choose from; or the one that was chosen, to forget it. */
export function CardmarketVersions({ open, onClose, ...rest }: VersionsProps) {
  return <Dialog open={open} onClose={onClose} title="Versions on Cardmarket"><Versions {...rest} onClose={onClose} /></Dialog>;
}

function Versions({ library, printing, link, onClose }: Omit<VersionsProps, "open">) {
  const keep = useKeepVersion(onClose);
  if (!link) return null;
  const { item, candidates, likeliest, disputed } = link;
  const before = link.recorded ?? null;
  const words = printingWords(library, printing);
  if (before?.cardmarket) {
    return (
      <>
        <p>Product {before.cardmarket} was chosen for {words}. Without this choice the app works it out again from names and prices.</p>
        {disputed && <p>The choice does not fit what is known of this set.</p>}
        <NotSavedNote change={keep} />
        <div className="actions">
          <Away to={candidates[0]!.url}>Look at it</Away>
          <Button small busy={keep.busy} onClick={() => keep.run({ item, stated: { ...before, cardmarket: null }, before, said: "Cardmarket version forgotten" })}>Forget the choice</Button>
        </div>
      </>
    );
  }
  return (
    <>
      <p>It is not certain which of these is {words}. Look at them on Cardmarket, then keep the right one.</p>
      {disputed && <p>Versions chosen for this set contradict each other.</p>}
      <List label="Versions">
        {candidates.map(({ cardmarket_product: product, amount, currency, url }, place) => (
          <Row
            key={product}
            title={amount === null ? "No price" : money(Number(amount), currency)}
            detail={likeliest && place === 0 ? `Likeliest · Product ${product}` : `Product ${product}`}
            actions={(
              <>
                <Away to={url} name={`Look at product ${product}`}>Look</Away>
                <Button small aria-label={`Keep product ${product}`} onClick={() => keep.run({ item, stated: { cardmarket: product, tcgplayer: before?.tcgplayer ?? null, source: "manual" }, before, said: keptWords(candidates[place]!, candidates) })}>Keep</Button>
              </>
            )}
          />
        ))}
      </List>
      <NotSavedNote change={keep} />
    </>
  );
}
