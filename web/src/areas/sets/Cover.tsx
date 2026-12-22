import { useState } from "react";

import { setPicture } from "../../data/addresses";
import type { CardSet } from "../../data/library";

/** The picture of a set, or its code and name where there is none. */
export function Cover({ set: { code, name }, soon = false, first = false }: { set: CardSet; soon?: boolean; first?: boolean }) {
  const [failed, setFailed] = useState<string>();
  const picture = setPicture(code);
  return (
    <span className="sets-cover">
      {picture === failed
        ? <span className="sets-plain" aria-hidden="true"><b>{code}</b>{!soon && <span>{name}</span>}</span>
        : <img src={picture} alt="" loading={first ? "eager" : "lazy"} decoding="async" onError={() => setFailed(picture)} />}
    </span>
  );
}
