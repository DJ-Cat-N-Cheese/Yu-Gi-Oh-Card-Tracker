import "./ProductPicture.css";

import { setPicture } from "../data/addresses";
import { useFailedPictures } from "./failedPicture";

/** A sealed product: its own picture (`own` is the address), else that of its set. Without one, the code of the set in the shape of a pack. */
export function ProductPicture({ codes, name, own }: { codes: readonly string[]; name: string; own?: string | undefined }) {
  const code = codes[0];
  const [failed, fail] = useFailedPictures();
  const picture = [own, code && setPicture(code)].find((one) => one && !failed.has(one));
  return (
    <span className="product-picture">
      {picture ? <img src={picture} alt="" loading="lazy" decoding="async" onError={() => fail(picture)} /> : <span aria-hidden="true">{code ?? name}</span>}
    </span>
  );
}
