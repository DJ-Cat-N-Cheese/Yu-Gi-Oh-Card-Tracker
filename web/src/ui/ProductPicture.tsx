import "./ProductPicture.css";

import { useState } from "react";

import { setPicture } from "../data/addresses";

/** A sealed product: its own picture (`own` is the address), else that of its set. Without one, the code of the set in the shape of a pack. */
export function ProductPicture({ codes, name, own }: { codes: readonly string[]; name: string; own?: string | undefined }) {
  const code = codes[0];
  const [failed, setFailed] = useState<readonly string[]>([]);
  const picture = [own, code && setPicture(code)].find((one) => one && !failed.includes(one));
  return (
    <span className="product-picture">
      {picture ? <img src={picture} alt="" loading="lazy" decoding="async" onError={() => setFailed((before) => [...before, picture])} /> : <span aria-hidden="true">{code ?? name}</span>}
    </span>
  );
}
