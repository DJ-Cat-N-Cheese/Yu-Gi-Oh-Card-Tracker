import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { LargePicture } from "../../ui/LargePicture";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row, Thumb } from "../../ui/Row";
import { ConnectDialog, sayDecided, unlessDecided } from "./assistant";
import { cardsCounted, changedDay, deckName, proposalsQuery } from "./data";
import { SECTIONS } from "./deck";
import { SECTION_NAMES } from "./DeckBoard";

type Proposal = components["schemas"]["DeckProposal"];
const cardsIn = (proposal: Proposal, section: (typeof SECTIONS)[number]) => proposal[section] ?? [];

const counted = (cards: readonly number[]) => [...cards.reduce((all, card) => all.set(card, (all.get(card) ?? 0) + 1), new Map<number, number>())];

const making = (id: string, folder: string, headers = {}) => take(api.POST("/api/v1/deck-proposals/{proposal_id}/apply", { params: { path: { proposal_id: id } }, body: { folder }, headers }));
const dismissing = (id: string, headers = {}) => take(api.POST("/api/v1/deck-proposals/{proposal_id}/dismiss", { params: { path: { proposal_id: id } }, headers }));
const bringBack = (id: string, headers = {}) => take(api.POST("/api/v1/deck-proposals/{proposal_id}/undo", { params: { path: { proposal_id: id } }, headers }));

/** Whole decks that an assistant proposed, and how to get one. None is a deck before somebody says so. */
export function Proposals({ library, folder }: { library: Library | undefined; folder: string }) {
  const client = useQueryClient();
  const { data } = useQuery(proposalsQuery);
  const [shown, setShown] = useState<Proposal>();
  const [connecting, setConnecting] = useState(false);
  const close = () => setShown(undefined);
  const make = useChange({
    send: ({ id }: Proposal, once) => unlessDecided(making(id, folder, once)),
    refreshes: ["decks"],
    onSaved: (done, { id }) => {
      close();
      if (done !== null) sayDecided(client, done ? `${deckName(done.deck.filename)} created` : "Deck created", (once) => bringBack(id, once), (once) => making(id, folder, once));
    },
  });
  const dismiss = useChange({
    send: ({ id }: Proposal, once) => unlessDecided(dismissing(id, once)),
    refreshes: ["decks"],
    onSaved: (done, { id, name }) => {
      close();
      if (done !== null) sayDecided(client, `${name} dismissed`, (once) => bringBack(id, once), (once) => dismissing(id, once));
    },
  });
  const nameOf = (passcode: number) => {
    const card = library?.cardOf.get(passcode);
    return (card === undefined ? undefined : library!.cards.name[card]) ?? `Card ${passcode}`;
  };
  const open = data?.proposals.filter(({ state }) => state === "open") ?? [];
  return (
    <div className="decks-assistant">
      <List label="From your assistant">
        {open.map((one) => (
          <Row
            key={one.id}
            before={<Thumb picture={cardsIn(one, "main").slice(0, 1).map((card) => cardPicture(card))[0]} icon="decks" />}
            title={one.name}
            detail={`Proposed by ${one.by}, ${changedDay(one.at)}, ${cardsCounted(SECTIONS.reduce((sum, section) => sum + cardsIn(one, section).length, 0))}`}
            onOpen={() => setShown(one)}
          />
        ))}
        <Row
          before={<Thumb icon="decks" />}
          title="Build with your assistant"
          detail="Describe a deck in Claude or another connected assistant. It sees your cards and puts a draft here."
          actions={<Button look="quiet" small onClick={() => setConnecting(true)}>How to connect</Button>}
        />
      </List>
      <Dialog
        open={shown !== undefined}
        onClose={close}
        title={shown?.name ?? ""}
        actions={shown && (
          <>
            <Button disabled={dismiss.busy || make.busy} onClick={() => dismiss.run(shown)}>Dismiss</Button>
            <Button look="main" busy={make.busy} onClick={() => make.run(shown)}>Create the deck</Button>
          </>
        )}
      >
        {shown && (
          <>
            <div className="decks-notes">
              <NotSavedNote change={make} />
              <NotSavedNote change={dismiss} />
            </div>
            {shown.asked && <p className="small">You asked: “{shown.asked}”</p>}
            <p className="decks-text">{shown.reason}</p>
            <LargePicture>
              {SECTIONS.filter((section) => cardsIn(shown, section).length > 0).map((section) => (
                <section key={section}>
                  <h3>{SECTION_NAMES[section]} {cardsIn(shown, section).length}</h3>
                  <List label={SECTION_NAMES[section]}>
                    {counted(cardsIn(shown, section)).map(([card, copies]) => <Row key={card} before={<Thumb picture={cardPicture(card)} />} title={nameOf(card)} figure={`${copies}×`} />)}
                  </List>
                </section>
              ))}
            </LargePicture>
          </>
        )}
      </Dialog>
      <ConnectDialog open={connecting} onClose={() => setConnecting(false)} />
    </div>
  );
}
