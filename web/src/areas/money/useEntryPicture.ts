import { useQuery } from "@tanstack/react-query";

import { cardPicture, setPicture } from "../../data/addresses";
import type { IconShape } from "../../ui/icons";
import { productsQuery, type Schemas } from "./data";

/** The picture of what a line is about: the card, or the set of a product; an icon for everything else. */
export function useEntryPicture(item: Schemas["ItemRef"] | null | undefined, image: number | null | undefined): { picture: string | undefined; icon: IconShape } {
  const sealed = item?.kind === "sealed";
  const { data } = useQuery({ ...productsQuery, enabled: sealed });
  const code = sealed ? data?.find(({ product }) => product.id === item.key)?.product.set_codes?.[0] : undefined;
  if (sealed) return { picture: code ? setPicture(code) : undefined, icon: "sealed" };
  return { picture: typeof image === "number" ? cardPicture(image) : undefined, icon: item?.kind === "card" ? "cards" : "tag" };
}
