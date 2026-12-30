import { ApiError } from "../api/errors";
import { ButtonLink } from "./Button";
import { Note } from "./Note";

/** What the ledger's state keeps from being shown, if that is why something failed. */
export const ledgerState = (error: unknown): "damaged" | "newer" | undefined =>
  error instanceof ApiError && error.code === "ledger_damaged" ? "damaged" : error instanceof ApiError && error.code === "ledger_newer" ? "newer" : undefined;

/** Purchases and sales cannot be read: said in the same words on every page that needs them. `hasCheck`: this is the page that repairs. */
export function LedgerNote({ state, hasCheck = false }: { state: "damaged" | "newer"; hasCheck?: boolean }) {
  if (state === "newer") return <Note kind="warn">Your purchases were saved by a newer version of OpenYuGi. Update the app to see them. Nothing is lost.</Note>;
  return <Note kind="bad" action={!hasCheck && <ButtonLink small to="/money/check">Look at it</ButtonLink>}><b>A part of your purchases and sales cannot be read.</b> Nothing new can be saved until this is repaired.</Note>;
}
