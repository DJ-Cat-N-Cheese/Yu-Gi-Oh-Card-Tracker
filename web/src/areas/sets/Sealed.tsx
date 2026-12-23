import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { productPhoto } from "../../data/addresses";
import type { CardSet } from "../../data/library";
import type { PriceValue } from "../../data/money";
import { productsOfSetQuery } from "../../data/products";
import { Away } from "../../ui/Away";
import { Button, ButtonLink } from "../../ui/Button";
import type { IconShape } from "../../ui/icons";
import { Note } from "../../ui/Note";
import { Price } from "../../ui/Price";
import { ProductChart } from "../../ui/ProductChart";
import { Row, Thumb } from "../../ui/Row";

type SetProduct = components["schemas"]["SetProductOut"];

/** Beyond so many, the cards below would start too far down. */
const AT_FIRST = 3;
const ICONS: Record<SetProduct["type"], IconShape> = {
  booster_box: "sealed", booster_pack: "sets", structure_deck: "decks", starter_deck: "decks", tin: "storage", special_edition: "copies", bundle: "copies", case: "tiles", other: "sealed",
};

const priceOf = ({ price: { amount, currency, state, date } }: SetProduct): PriceValue => ({ amount: amount === null ? null : Number(amount), currency, state, date });

/** The sealed products of a set. A press shows how the price of one went. Nothing where none is known. */
export function Sealed({ set, showPrices }: { set: CardSet; showPrices: boolean }) {
  const { data, error, refetch } = useQuery(productsOfSetQuery(set));
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<string>();
  if (!data) return error && <Note kind="warn" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The sealed products could not be loaded. {messageOf(error)}</Note>;
  if (data.length === 0) return null;
  // A button for a single one more would take the place of that one.
  const shown = all || data.length <= AT_FIRST + 1 ? data : data.slice(0, AT_FIRST);
  return (
    <section className="sets-sealed">
      <ul className="list" aria-label="Sealed products">
        {shown.map((one) => (
          <Product key={one.id} product={one} showPrice={showPrices} isOpen={open === one.id} onOpen={() => setOpen(open === one.id ? undefined : one.id)} />
        ))}
      </ul>
      {shown.length < data.length && <Button small look="quiet" onClick={() => setAll(true)}>{`All ${data.length} products`}</Button>}
    </section>
  );
}

function Product({ product, showPrice, isOpen, onOpen }: { product: SetProduct; showPrice: boolean; isOpen: boolean; onOpen: () => void }) {
  const { id, name, own, type, url } = product;
  return (
    <>
      <Row
        before={<Thumb picture={own?.picture ? productPhoto(own.id, own.picture) : undefined} icon={ICONS[type]} />}
        title={name} figure={showPrice && <Price price={priceOf(product)} />} expanded={isOpen} onOpen={onOpen}
      />
      {isOpen && (
        <li className="sets-product">
          <ProductChart id={own?.id ?? id} name={name} label={name} />
          <div className="sets-actions">
            {own && <ButtonLink small to={`/sealed?${new URLSearchParams({ product: own.id })}`}>Your copies</ButtonLink>}
            <Away to={url}>Cardmarket</Away>
          </div>
        </li>
      )}
    </>
  );
}
