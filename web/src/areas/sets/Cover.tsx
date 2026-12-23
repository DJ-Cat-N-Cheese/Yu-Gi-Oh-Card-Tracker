import type { CSSProperties } from "react";

import { cardPicture } from "../../data/addresses";
import type { CardSet } from "../../data/library";
import type { Rarest } from "./list";
import { useFailedPictures } from "../../ui/failedPicture";

/** The picture of a set. Without one its code with a fan of its rarest cards, or its name while no card is known. */
export function Cover({ set: { id, code, name, picture }, rarest, soon = false, first = false }: { set: CardSet; rarest: Rarest; soon?: boolean; first?: boolean }) {
  const [failed, fail] = useFailedPictures();
  return (
    <span className="sets-cover">
      {!picture || failed.has(picture)
        ? <Drawn code={code} name={soon ? undefined : name} images={rarest(id)} />
        // 1.6x: about its real size on a sharp screen. The style makes a larger one smaller, but none larger.
        : <img src={picture} srcSet={`${picture} 1.6x`} alt="" loading={first ? "eager" : "lazy"} decoding="async" onError={() => fail(picture)} />}
    </span>
  );
}

/** A colour for each code, so that drawn covers side by side can be told apart. */
const hue = (code: string) => [...code].reduce((sum, letter) => (sum * 31 + letter.charCodeAt(0)) % 360, 7);

function Drawn({ code, name, images }: { code: string; name: string | undefined; images: readonly number[] }) {
  const [failed, fail] = useFailedPictures();
  const shown = images.filter((image) => !failed.has(cardPicture(image)));
  return (
    <span className="sets-plain" aria-hidden="true" style={{ "--hue": hue(code) } as CSSProperties}>
      <b>{code}</b>
      {shown.length > 0
        // The rarest in the middle and on top, the others in turn to its left and right.
        ? <span className={shown.length === 1 ? "sets-fan sets-fan--one" : "sets-fan"}>{shown.map((image, at) => <img key={image} src={cardPicture(image)} alt="" loading="lazy" decoding="async" style={{ zIndex: shown.length - at, "--at": Math.ceil(at / 2) * (at % 2 ? -1 : 1) } as CSSProperties} onError={() => fail(cardPicture(image))} />)}</span>
        : name && <span>{name}</span>}
    </span>
  );
}
