import "./ProductChart.css";

import { useQuery } from "@tanstack/react-query";

import { messageOf } from "../api/errors";
import { historyQuery } from "../data/products";
import { Button } from "./Button";
import { Loading } from "./Loading";
import { loadLater } from "./loadLater";
import { Note } from "./Note";
import { reloadPage } from "./reloadPage";

const chart = loadLater(() => import("./chart/PriceChart"));

/** How the price of a sealed product went. Loads its prices when it is shown. `id`: an own product, or `cm-` and Cardmarket's number. */
export function ProductChart({ id, name, label }: { id: string; name: string; label: string }) {
  const { data, error, refetch } = useQuery(historyQuery(id));
  const { module: drawing, failed } = chart.useLater(true);
  if ((error && data === undefined) || failed) {
    return <Note kind="bad" action={<Button small onClick={() => void (failed ? reloadPage() : refetch())}>{failed ? "Reload the page" : "Try again"}</Button>}>The price history could not be loaded.{error && ` ${messageOf(error)}`}</Note>;
  }
  if (data === undefined || !drawing) return <div className="product-chart"><Loading lines={5} label="Loading the price history" /></div>;
  if (data === null || data.series.every(({ points }) => points.length === 0)) return <p className="small">No source has a price for it yet.</p>;
  return <drawing.PriceChart history={data} name={name} label={label} />;
}
