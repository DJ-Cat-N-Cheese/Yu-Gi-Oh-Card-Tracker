import type { ReactNode } from "react";
import { queryOptions, useQuery } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { stacksOfPrinting } from "../../data/copies";
import { entryOf, type Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { fullCardQuery, variantOf } from "./queries";

const NEW_TAB = "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6";

/** Which product of Cardmarket this printing is, with the addresses. They are all made by the server. */
const productLinkQuery = (item: string | undefined) =>
  queryOptions({
    queryKey: ["app", "product-link", item],
    queryFn: ({ signal }) => take(api.GET("/api/v1/prices/links", { params: { query: { item: item! } }, signal })),
    enabled: item !== undefined,
  });

export function useProductLink(library: Library, card: number, printing: number) {
  const id = library.cards.id[card]!;
  const full = useQuery(fullCardQuery(id));
  const [own] = printing < 0 ? [] : stacksOfPrinting(library, printing); // a printing that only the collection has
  const variant = printing < 0 || !full.data ? undefined : variantOf(library, printing, full.data) ?? (own === undefined ? undefined : entryOf(library, own).variant_id ?? undefined);
  const link = useQuery(productLinkQuery(variant && `card:${id}/${variant}`));
  const failed = (full.isError && !full.data) || (link.isError && !link.data);
  return { data: link.data, failed, retry: () => void (full.data ? link : full).refetch() };
}
export type ProductLinkOf = ReturnType<typeof useProductLink>;

/** A button to a page of Cardmarket, in a new tab. A magnifier: not the page of this printing, only a search for it. */
export function Away({ to, name, isSearch = false, children }: { to: string; name?: string; isSearch?: boolean; children: ReactNode }) {
  return <a className="btn btn--small" href={to} target="_blank" rel="noopener noreferrer" aria-label={name}>{children}<Icon name={isSearch ? "search" : NEW_TAB} /></a>;
}

/** Stands with the price. Its place is there from the start, so nothing moves when it is known. */
export function CardmarketLink({ link: { data, failed, retry }, onChoose }: { link: ProductLinkOf; onChoose: () => void }) {
  return (
    <span className="card-shop">
      {failed ? <Button small onClick={retry}>Load the Cardmarket link</Button>
        : !data ? null
        : data.cardmarket_url ? <Away to={data.cardmarket_url}>Cardmarket</Away>
        : data.candidates.length > 0 ? <Button small onClick={onChoose}>{`Cardmarket, ${data.candidates.length}\u00a0${data.candidates.length === 1 ? "version" : "versions"}`}</Button>
        : data.cardmarket_search && <Away to={data.cardmarket_search} isSearch><span><span className="card-shop-more">Search on </span>Cardmarket</span></Away>}
    </span>
  );
}
