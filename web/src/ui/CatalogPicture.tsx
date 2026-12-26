import type { ComponentProps } from "react";

import { cardPicture } from "../data/addresses";
import { useFailedPictures } from "./failedPicture";
import { ICONS } from "./icons";

/** The two cards of `Thumb`, in the shape of a card: it takes the place of the picture, so it needs no rules of its own. */
export const NO_PICTURE = `data:image/svg+xml,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 59 86"><path transform="translate(17.5 31)" d="${ICONS.cards}" fill="none" stroke="#a59db4" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
)}`;

type Rest = Omit<ComponentProps<"img">, "src" | "onError">;

/** A small picture of a card. If it cannot be loaded, the usual sign stands there. */
export function SmallPicture({ address, className = "", alt = "", ...rest }: { address: string } & Rest) {
  const [failed, fail] = useFailedPictures();
  const none = failed.has(address);
  return <img {...rest} src={none ? NO_PICTURE : address} alt={alt} className={none ? `${className} no-picture`.trim() : className || undefined} onError={() => { if (!none) fail(address); }} />;
}

/** That of an artwork. There may be none, for example of one that no source has. */
export const CatalogPicture = ({ image, ...rest }: { image: number } & Rest) => <SmallPicture address={cardPicture(image)} {...rest} />;
