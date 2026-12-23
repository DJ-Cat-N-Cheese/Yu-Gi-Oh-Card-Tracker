import type { Library } from "../../data/library";
import { useFailedPictures } from "../failedPicture";
import type { Details } from "./answer";

/** Left, top, right, bottom, as shares of the straightened card. */
type Place = readonly [number, number, number, number];
const CARD = 268 / 391;
/** Where the scanner reads these lines on a card: `EDITION_PLACES` in `scanner/core/portrait.py`, the code beside them. */
const CODE: Place = [0.58, 0.695, 0.94, 0.765];
const PENDULUM_CODE: Place = [0.03, 0.9, 0.45, 1];
const EDITION: readonly Place[] = [[0.08, 0.708, 0.36, 0.758], [0.17, 0.955, 0.37, 0.997]];

/** The line of the own card that answers the question, large. Without a straightened picture nobody knows where it is. */
export function CloseUps({ details, part, library }: { details: Details; part: "printing" | "edition"; library: Library | undefined }) {
  const { card_url: address, card_id: card } = details;
  const [failed, fail] = useFailedPictures();
  if (!address || failed.has(address)) return null;
  const at = card === null ? undefined : library?.cardOf.get(card);
  const isPendulum = at !== undefined && (library!.cards.scale[at] ?? null) !== null;
  const places = part === "edition" ? EDITION : isPendulum ? [CODE, PENDULUM_CODE] : [CODE];
  const what = part === "edition" ? "Where the edition is printed" : "Where the set code is printed";
  return (
    <div className="review-close" role="img" aria-label={what}>
      {places.map(([left, top, right, bottom]) => (
        <span key={top} style={{ aspectRatio: ((right - left) * CARD) / (bottom - top) }}>
          <img src={address} alt="" onError={() => fail(address)} style={{ width: `${100 / (right - left)}%`, left: `${(-100 * left) / (right - left)}%`, top: `${(-100 * top) / (bottom - top)}%` }} />
        </span>
      ))}
    </div>
  );
}
