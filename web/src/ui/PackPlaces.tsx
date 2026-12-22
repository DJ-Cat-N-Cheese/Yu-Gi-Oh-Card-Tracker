import "./PackPlaces.css";

import { cardPicture } from "../data/addresses";
import { imageOf, type OpeningDetail, type Pack } from "../data/openings";
import { Thumb } from "./Row";

const MOST = 30;
/** The places of the pack in progress: what lies there already, what waits in Review, what is still to come. */
export function PackPlaces({ opening: { pulls, undecided }, pack: { pack, size } }: { opening: OpeningDetail; pack: Pick<Pack, "pack" | "size"> }) {
  const inIt = pulls.filter((pull) => pull.pack === pack);
  const waiting = undecided.filter((one) => one.pack === pack);
  const taken = inIt.length + waiting.length;
  const free = Math.min(MOST, Math.max(0, (size ?? 0) - taken));
  return (
    <ol className="pack-places" aria-label={`Places of pack ${pack}`}>
      {inIt.map((pull) => {
        const image = imageOf(pull);
        const name = pull.item.label || pull.item.key;
        return <li key={pull.id} className="pack-place--card" data-tip={name}><Thumb picture={image === null ? undefined : cardPicture(image)} /><span className="sr">{name}</span></li>;
      })}
      {waiting.map(({ source_ref: ref }) => <li key={ref} className="pack-place--open"><span aria-hidden="true">?</span><span className="sr">In Review</span></li>)}
      {Array.from({ length: free }, (_, index) => <li key={index}>{taken + index + 1}</li>)}
    </ol>
  );
}
