import "./ProductPicture.css";

import { useState } from "react";

import { setPicture } from "../data/addresses";

/** A sealed product: the picture of its set. Without one, the code of the set in the shape of a pack. */
export function ProductPicture({ codes, name }: { codes: readonly string[]; name: string }) {
  const code = codes[0];
  const [failed, setFailed] = useState<string>();
  const picture = code && setPicture(code);
  return (
    <span className="product-picture">
      {picture && picture !== failed ? <img src={picture} alt="" loading="lazy" decoding="async" onError={() => setFailed(picture)} /> : <span aria-hidden="true">{code ?? name}</span>}
    </span>
  );
}
