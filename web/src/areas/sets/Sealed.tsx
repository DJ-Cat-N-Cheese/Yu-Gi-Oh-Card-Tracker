import { useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";

import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { productPhoto } from "../../data/addresses";
import type { CardSet, SetProduct } from "../../data/library";
import { NO_PRICE, type PriceValue } from "../../data/money";
import { productsOfSetQuery } from "../../data/products";
import { Away } from "../../ui/Away";
import { Button, ButtonLink } from "../../ui/Button";
import type { IconShape } from "../../ui/icons";
import { Note } from "../../ui/Note";
import { Price } from "../../ui/Price";
import { ProductChart } from "../../ui/ProductChart";
import { Row, Thumb } from "../../ui/Row";

/** Beyond so many, the cards below would start too far down. */
const AT_FIRST = 3;
const ICONS: Record<SetProduct["type"], IconShape> = {
  booster_box: "sealed", booster_pack: "sets", structure_deck: "decks", starter_deck: "decks", tin: "storage", special_edition: "copies", bundle: "copies", case: "tiles", other: "sealed",
};

const priceOf = ({ price: { amount, currency, state, date } }: components["schemas"]["SetProductOut"]): PriceValue => ({ amount: amount === null ? null : Number(amount), currency, state, date });

/**
 * The sealed products of a set. A press shows how the price of one went. Nothing where none is known.
 * Their names are part of the catalog, so all lines have their place at once; the prices come into it later.
 */
export function Sealed({ set, showPrices }: { set: CardSet; showPrices: boolean }) {
  const { products } = set;
  const { data, error, refetch } = useQuery({ ...productsOfSetQuery(set), enabled: products.length > 0 });
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<string>();
  if (products.length === 0) return null;
  // A button for a single one more would take the place of that one.
  const shown = all || products.length <= AT_FIRST + 1 ? products : products.slice(0, AT_FIRST);
  return (
    <section className="sets-sealed">
      <ul className="list" aria-label="Sealed products">
        {shown.map((one) => {
          const now = data?.find(({ id }) => id === one.id);
          const own = now?.own ?? [];
          const pictured = own.find(({ picture }) => picture);
          const copies = own.filter((mine) => mine.copies > 0);
          const isOpen = open === one.id;
          return (
            <Fragment key={one.id}>
              <Row
                before={<Thumb picture={pictured?.picture ? productPhoto(pictured.id, pictured.picture) : undefined} icon={ICONS[one.type]} />}
                title={one.name} expanded={isOpen} onOpen={() => setOpen(isOpen ? undefined : one.id)}
                figure={showPrices && (!data && error ? <span className="price price--none">Not loaded</span> : <Price price={now ? priceOf(now) : data && NO_PRICE} narrow day />)}
              />
              {isOpen && (
                <li className="sets-product">
                  {!data && error && <Note kind="warn" action={<Button small onClick={() => void refetch()}>Try again</Button>}>Its price of today could not be loaded. {messageOf(error)}</Note>}
                  <ProductChart id={own[0]?.id ?? one.id} name={one.name} label={one.name} />
                  <div className="sets-actions">
                    {copies.map(({ id, name }) => <ButtonLink key={id} small to={`/sealed?${new URLSearchParams({ product: id })}`}>{copies.length === 1 ? "Your copies" : name}</ButtonLink>)}
                    {now && <Away to={now.url}>Cardmarket</Away>}
                  </div>
                </li>
              )}
            </Fragment>
          );
        })}
      </ul>
      {shown.length < products.length && <Button small look="quiet" onClick={() => setAll(true)}>{`All ${products.length} products`}</Button>}
    </section>
  );
}
