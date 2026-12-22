import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { type From, type OpeningDetail, useLedgerChange } from "../../data/openings";

type Schemas = components["schemas"];
type Key = { "Idempotency-Key": string };
/** What is done to an opening. Each is one press with one Undo. */
export type Act = { say: string } & (
  | { do: "change"; body: Partial<Schemas["OpeningChange"]> }
  | { do: "pack"; pack: number; closed: boolean; cards?: number | undefined }
  | { do: "take" | "back"; packs: number }
  | { do: "prices"; resettle: boolean }
  | { do: "tick"; slots?: Record<string, number> | undefined; into: Schemas["NewCopiesInput"] }
  | { do: "finish"; body: Partial<Schemas["FinishOpening"]> }
  | { do: "reopen" | "cancel" }
);

function send(id: string, act: Act, headers: Key): Promise<{ operation_id: string | null; warnings?: string[] }> {
  const params = { path: { opening_id: id } };
  switch (act.do) {
    case "change": return take(api.PATCH("/api/v1/openings/{opening_id}", { params, body: { contents_from_product: false, ...act.body }, headers }));
    case "pack": return take(api.PUT("/api/v1/openings/{opening_id}/packs/{pack}", { params: { path: { opening_id: id, pack: act.pack } }, body: { closed: act.closed, ...(act.cards !== undefined && { actual_cards: act.cards }) }, headers }));
    case "take": return take(api.POST("/api/v1/openings/{opening_id}/packs/take-out", { params, body: { packs: act.packs }, headers }));
    case "back": return take(api.POST("/api/v1/openings/{opening_id}/packs/put-back", { params, body: { packs: act.packs }, headers }));
    case "prices": return take(api.POST("/api/v1/openings/{opening_id}/prices", { params, body: { resettle: act.resettle }, headers }));
    case "tick": return take(api.POST("/api/v1/openings/{opening_id}/contents", { params, body: { ...(act.slots && { slots: act.slots }), into: act.into }, headers }));
    case "finish": return take(api.POST("/api/v1/openings/{opening_id}/finish", { params, body: { accept_missing_cards: false, accept_unknown_split: false, ...act.body }, headers }));
    case "reopen": return take(api.POST("/api/v1/openings/{opening_id}/reopen", { params, headers }));
    case "cancel": return take(api.DELETE("/api/v1/openings/{opening_id}", { params, headers }));
  }
}

export function useOpeningAct({ id }: Pick<OpeningDetail, "id">, onSaved?: (act: Act) => void) {
  return useLedgerChange((act: Act, key) => send(id, act, key), ({ say }) => say, (_, act) => onSaved?.(act), ["collections"]);
}

/** Cards that are recorded already: into another pack or product, or out of all of them. */
export function useMovePulls(onSaved: () => void) {
  return useLedgerChange(
    ({ cards, opening, pack }: { cards: readonly string[]; say: string } & Pick<From, "opening" | "pack">, key) => (opening === null
      ? take(api.POST("/api/v1/openings/cards/release", { body: { cards: [...cards] }, headers: key }))
      : take(api.POST("/api/v1/openings/cards/move", { body: { cards: [...cards], opening_id: opening, ...(pack !== undefined && { pack }) }, headers: key }))),
    ({ say }) => say, () => onSaved(),
  );
}
