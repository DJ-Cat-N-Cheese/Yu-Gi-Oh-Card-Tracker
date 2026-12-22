import { useQuery } from "@tanstack/react-query";

import { messageOf } from "../../api/errors";
import { longDate } from "../../data/money";
import { centsOf } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Loading } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { Note } from "../../ui/Note";
import { reloadPage } from "../../ui/reloadPage";
import { List, Row } from "../../ui/Row";
import { historyQuery, ownPictureOf } from "./data";
import { countOf, euro, languageOf, type Product, TYPES } from "./words";

const chart = loadLater(() => import("../../ui/chart/PriceChart"));

/** Under the pressed product: how its price went, where it comes from, and each purchase. */
export function ProductDetails({ item: { product, stock } }: { item: Product }) {
  const own = ownPictureOf(product);
  const lots = stock.lots.filter(({ remaining }) => remaining > 0);
  return (
    <section className="sealed-details" aria-label={product.name}>
      {own && <img className="sealed-photo" src={own} alt={`Your own: ${product.name}`} loading="lazy" decoding="async" />}
      <Chart id={product.id} name={product.name} label={TYPES[product.type]} />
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

function Chart({ id, name, label }: { id: string; name: string; label: string }) {
  const { data, error, refetch } = useQuery(historyQuery(id));
  const { module: drawing, failed } = chart.useLater(true);
  if ((error && data === undefined) || failed) {
    return <Note kind="bad" action={<Button small onClick={() => void (failed ? reloadPage() : refetch())}>{failed ? "Reload the page" : "Try again"}</Button>}>The price history could not be loaded.{error && ` ${messageOf(error)}`}</Note>;
  }
  if (data === undefined || !drawing) return <div className="sealed-chart"><Loading lines={5} label="Loading the price history" /></div>;
  if (data === null || data.series.every(({ points }) => points.length === 0)) return <p className="small">No source has a price for it yet.</p>;
  return <drawing.PriceChart history={data} name={name} label={label} />;
}
