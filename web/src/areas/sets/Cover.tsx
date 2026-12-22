import { type CSSProperties, useState } from "react";

import { cardPicture, setPicture } from "../../data/addresses";
import type { CardSet } from "../../data/library";
import type { Rarest } from "./list";

/** The picture of a set. Without one its code with a fan of its rarest cards, or its name while no card is known. */
export function Cover({ set: { id, code, name, picture: own }, rarest, soon = false, first = false }: { set: CardSet; rarest: Rarest; soon?: boolean; first?: boolean }) {
  const [failed, setFailed] = useState<string>();
  const picture = setPicture(code, own);
  return (
    <span className="sets-cover">
      {picture === failed
        ? <Drawn code={code} name={soon ? undefined : name} images={rarest(id)} />
        : <img src={picture} alt="" loading={first ? "eager" : "lazy"} decoding="async" onError={() => setFailed(picture)} />}
    </span>
  );
}

function Drawn({ code, name, images }: { code: string; name: string | undefined; images: readonly number[] }) {
  const [failed, setFailed] = useState<ReadonlySet<number>>(new Set());
  const shown = images.filter((image) => !failed.has(image));
  return (
    <span className="sets-plain" aria-hidden="true">
      <b>{code}</b>
      {shown.length > 0
        // The rarest in the middle and on top, the others in turn to its left and right.
        ? <span className="sets-fan">{shown.map((image, at) => <img key={image} src={cardPicture(image)} alt="" loading="lazy" decoding="async" style={{ zIndex: shown.length - at, "--at": Math.ceil(at / 2) * (at % 2 ? -1 : 1) } as CSSProperties} onError={() => setFailed((before) => new Set(before).add(image))} />)}</span>
        : name && <span>{name}</span>}
    </span>
  );
}
