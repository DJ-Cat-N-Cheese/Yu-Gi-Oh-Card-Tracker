import { longDate } from "../../data/money";
import { centsOf } from "../../data/openings";
import { ProductChart } from "../../ui/ProductChart";
import { List, Row } from "../../ui/Row";
import { ownPictureOf } from "./data";
import { countOf, euro, languageOf, type Product, TYPES } from "./words";

/** Under the pressed product: how its price went, where it comes from, and each purchase. */
export function ProductDetails({ item: { product, stock } }: { item: Product }) {
  const own = ownPictureOf(product);
  const lots = stock.lots.filter(({ remaining }) => remaining > 0);
  return (
    <section className="sealed-details" aria-label={product.name}>
      {own && <img className="sealed-photo" src={own} alt={`Your own: ${product.name}`} loading="lazy" decoding="async" />}
      <ProductChart id={product.id} name={product.name} label={TYPES[product.type]} />
      {lots.length > 0 && (
        <List label="Purchases">
          {lots.map((lot) => {
            const cost = centsOf(lot.remaining_cost);
            return (
              <Row
                key={lot.id} title={longDate(lot.date)}
                detail={[countOf(lot.remaining, "copy", "copies"), languageOf(lot), lot.expected > 0 && `${lot.expected} on the way`, lot.origin === "open" && "from an opened product", lot.unknown_reason !== "no price recorded" && lot.unknown_reason].filter(Boolean).join(", ")}
                figure={cost === null ? <small>Price unknown</small> : `${lot.cost_status === "provisional" ? "≈ " : ""}${euro(cost)}`} {...(lot.origin === "buy" && { to: `/money/purchases/${encodeURIComponent(lot.transaction_id)}` })}
              />
            );
          })}
        </List>
      )}
      {product.stored_in && <p>Stored: {product.stored_in}</p>}
      {product.note && <p>{product.note}</p>}
    </section>
  );
}
