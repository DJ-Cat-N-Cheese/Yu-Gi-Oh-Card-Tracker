import { useQuery } from "@tanstack/react-query";

import { cardPicture, setPicture } from "../../data/addresses";
import { productsQuery } from "../../data/products";
import type { IconShape } from "../../ui/icons";
import type { Schemas } from "./data";

/** The picture of what a line is about: the card, or the set of a product; an icon for everything else. */
export function useEntryPicture(item: Schemas["ItemRef"] | null | undefined, image: number | null | undefined): { picture: string | undefined; icon: IconShape } {
  const sealed = item?.kind === "sealed";
  const { data } = useQuery({ ...productsQuery, enabled: sealed });
  const code = sealed ? data?.find(({ product }) => product.id === item.key)?.product.set_codes?.[0] : undefined;
  if (sealed) return { picture: code ? setPicture(code) : undefined, icon: "sealed" };
  // An entry written without its artwork shows the first one of the card.
  const shown = image ?? (item?.kind === "card" ? Number(item.key.split("/")[0]) : undefined);
  return { picture: shown === undefined ? undefined : cardPicture(shown), icon: item?.kind === "card" ? "cards" : "tag" };
}
