import { useQueryClient } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { money } from "../../data/money";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { sayUndoable } from "../../data/undo";
import { say } from "../../ui/say";
import { Away } from "../../ui/Away";
import { printingWords, type Schemas } from "./queries";

type Stated = Schemas["StatedLink"] | null;
type Choice = Pick<Schemas["StatedLink"], "cardmarket" | "tcgplayer" | "source" | "url" | "note"> | null;

const state = (item: string, stated: Choice, once: Record<"Idempotency-Key", string>) =>
  stated && (stated.cardmarket || stated.tcgplayer)
    ? take(api.PUT("/api/v1/prices/links", {
      body: { item, cardmarket_product: stated.cardmarket ?? null, tcgplayer_product: stated.tcgplayer ?? null, source: stated.source ?? "manual", source_url: stated.url ?? null, note: stated.note ?? null, chosen: Boolean(stated.cardmarket) },
      headers: once,
    }))
    : take(api.DELETE("/api/v1/prices/links", { params: { query: { item } }, headers: once }));

type Candidate = Schemas["LinkCandidate"];

/** What keeping a version means for the rest of its set. */
function keptWords({ settles }: Candidate): string {
  if (settles) return `Version kept, also for ${settles} other ${settles === 1 ? "card" : "cards"} of this set. The prices follow later`;
  return "Version kept, for this card only. The price follows later";
}

interface Change {
  item: string;
  stated: Choice;
  before: Stated;
  said: string;
}

/** Keeps the version that somebody chose, or forgets it. */
function useKeepVersion(onDone: () => void) {
  const client = useQueryClient();
  const takeBack = async (item: string, before: Stated, made: string) => {
    try {
      // The server knows what was there; the page only says which one, and what it takes back.
      await take(api.POST("/api/v1/prices/links/undo", { body: { item, recorded_at: before?.recorded_at ?? null, made } }));
      say("Undone");
    } catch (error) {
      say(error instanceof ApiError && error.status === 409 ? "Not undone: the version was chosen again since." : "Not undone. Try it again on the page of the card.", { bad: true });
    }
    void client.invalidateQueries({ queryKey: ["app"] });
  };
  return useChange({
    send: ({ item, stated }: Change, once) => state(item, stated, once),
    refreshes: ["app"],
    onSaved: (saved, { item, before, said }) => {
      sayUndoable(said, () => void takeBack(item, before, saved?.recorded?.recorded_at ?? ""));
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
  const { item, candidates, likeliest, disputed, method } = link;
  const before = link.recorded ?? null;
  const words = printingWords(library, printing);
  if (before?.cardmarket) {
    const counts = method === "recorded";
    return (
      <>
        {counts && !before.moved && <p>Product {before.cardmarket} was chosen for {words}. Without this choice the app works it out again from names and prices.</p>}
        {counts && before.moved && <p>Product {before.cardmarket} was chosen before this card was corrected to {words}. It counts for this printing only.</p>}
        {!counts && <p>{words} is certainly product {candidates[0]!.cardmarket_product}. Product {before.cardmarket}, chosen before the card was corrected, is not used.</p>}
        {counts && disputed && <p>The choice does not fit what is known of this set.</p>}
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
      <p>It is not known which of these is {words}. Look at them on Cardmarket, then keep the right one.</p>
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
                <Button small aria-label={`Keep product ${product}`} onClick={() => keep.run({ item, stated: { cardmarket: product, tcgplayer: before?.tcgplayer ?? null, source: "manual" }, before, said: keptWords(candidates[place]!) })}>Keep</Button>
              </>
            )}
          />
        ))}
      </List>
      <NotSavedNote change={keep} />
    </>
  );
}
