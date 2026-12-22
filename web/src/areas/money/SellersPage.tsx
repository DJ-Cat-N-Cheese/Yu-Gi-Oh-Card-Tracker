import "./money.css";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button, ButtonLink } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { useMedia } from "../../ui/useMedia";
import { isTold, reasonOf, type Seller, sellersQuery, useSellers } from "./data";
import { amount, dayWords, number, platformName, some } from "./words";

const spentOf = ({ spent }: Seller): string => spent.map((one) => amount(one.amount, one.currency)).join(", ") || "unknown";
const missingOf = ({ spent }: Seller): number => spent.reduce((sum, { without_price: missing }) => sum + missing, 0);
const daysOf = (days: number | null): string => (days === null ? "unknown" : some(days, "day"));
const lookOf = ({ not_received: gone, on_the_way: way }: Seller): string => [gone > 0 && `${number(gone)} not received`, way > 0 && `${number(way)} on the way`].filter(Boolean).join(", ");
const addressOf = ({ id }: Seller): string => `/money/purchases?seller=${encodeURIComponent(id)}`;

/** From whom it was bought, how often, and how long that usually takes. */
export function Component() {
  const { data, error, refetch } = useQuery(sellersQuery);
  const isWide = useMedia("(min-width: 1000px)");
  const change = useSellers();
  const sellers = data?.sellers ?? [];
  const platforms = new Set(sellers.map(({ platform }) => platform)).size > 1;
  const separate = (seller: Seller) => seller.names.length > 1 && (
    <MenuButton label={`More for ${seller.name}`} entries={[{ label: "Take the names apart", hint: seller.names.join(", "), icon: "copies", onSelect: () => change.run({ separate: seller.id }) }]} />
  );
  return (
    <Page
      title="Sellers"
      intro={sellers.length > 0 && <ul className="money-figures" aria-label="Figures"><li><b>{number(sellers.length)}</b> {sellers.length === 1 ? "seller" : "sellers"}</li><li><b>{number(sellers.reduce((sum, { orders }) => sum + orders, 0))}</b> orders</li></ul>}
      actions={<div className="money-actions"><ButtonLink to="/money/purchases"><Icon name="back" />All purchases</ButtonLink></div>}
    >
      {data?.alike.map((group) => {
        const found = group.map((id) => sellers.find((seller) => seller.id === id)).filter((one) => one !== undefined);
        return found.length > 1 && <Alike key={group.join()} sellers={found} change={change} />;
      })}
      <NotSavedNote change={change} />
      {error && !data ? !isTold(error) && (
        <Empty icon="warning" title="The sellers could not be loaded" action={<Button look="main" onClick={() => void refetch()}>Try again</Button>}>Nothing is lost. {reasonOf(error)}</Empty>
      ) : !data ? <LoadingRows label="Loading the sellers" /> : sellers.length === 0 ? (
        <Empty icon="tag" title="No sellers yet" action={<ButtonLink look="main" to="/import">Import order</ButtonLink>}>Every order that names its seller is counted here.</Empty>
      ) : isWide ? (
        <table className="money-table">
          <thead><tr><th scope="col">Seller</th>{["Orders", "Cards", "Spent", "Sent after", "In transit", "Not received", "Last order"].map((name) => <th key={name} scope="col" className="num">{name}</th>)}<th scope="col"><span className="sr">More</span></th></tr></thead>
          <tbody>
            {sellers.map((seller) => (
              <tr key={seller.id}>
                <th scope="row"><Link to={addressOf(seller)}><b>{seller.name}</b></Link>{(platforms || seller.names.length > 1) && <small>{[platforms && platformName(seller.platform), seller.names.length > 1 && `also ${seller.names.filter((name) => name !== seller.name).join(", ")}`].filter(Boolean).join(", ")}</small>}</th>
                <td className="num">{number(seller.orders)}</td>
                <td className="num">{number(seller.copies)}</td>
                <td className="num">{spentOf(seller)}{missingOf(seller) > 0 && <small>{number(missingOf(seller))} without a price</small>}</td>
                <Days days={seller.days_until_sent} of={seller.days_until_sent_of} orders={seller.orders} />
                <Days days={seller.days_in_transit} of={seller.days_in_transit_of} orders={seller.orders} />
                <td className="num">{lookOf(seller) && <span className="money-look">{lookOf(seller)}</span>}</td>
                <td className="num">{seller.last_order ? dayWords(seller.last_order) : <span className="money-unknown">unknown</span>}{seller.first_order && seller.first_order !== seller.last_order && <small>since {dayWords(seller.first_order)}</small>}</td>
                <td className="num">{separate(seller)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="money-rows">
          <List label="Sellers">
            {sellers.map((seller) => (
              <Row
                key={seller.id} to={addressOf(seller)} title={seller.name} figure={spentOf(seller)} actions={separate(seller)}
                detail={(
                  <span className="money-detail">
                    {[platforms && platformName(seller.platform), some(seller.orders, "order"), some(seller.copies, "card"), seller.last_order && `last ${dayWords(seller.last_order)}`].filter(Boolean).join(", ")}
                    <span className="money-origin">
                      {seller.days_until_sent === null && seller.days_in_transit === null ? "Days unknown" : `Sent after ${daysOf(seller.days_until_sent)}, ${daysOf(seller.days_in_transit)} in transit`}
                      {lookOf(seller) && <>, <span className="money-look">{lookOf(seller)}</span></>}
                    </span>
                  </span>
                )}
              />
            ))}
          </List>
        </div>
      )}
      {(data?.orders_without_seller ?? 0) > 0 && <p className="small">{some(data!.orders_without_seller, "order names", "orders name")} no seller.</p>}
    </Page>
  );
}

function Days({ days, of, orders }: { days: number | null; of: number; orders: number }) {
  return <td className="num">{days === null ? <span className="money-unknown">unknown</span> : daysOf(days)}{days !== null && of < orders && <small>from {some(of, "order")}</small>}</td>;
}

/** Names that differ only in how they are written. They are never joined without being asked. */
function Alike({ sellers, change }: { sellers: readonly Seller[]; change: ReturnType<typeof useSellers> }) {
  const [at, setAt] = useState(0);
  const byOrders = sellers.toSorted((a, b) => b.orders - a.orders);
  const { name } = byOrders[at % byOrders.length]!;
  const ids = sellers.map(({ id }) => id);
  return (
    <div className="money-check">
      <Note kind="warn">{byOrders.map((seller, index) => <span key={seller.id}>{index > 0 && (index === byOrders.length - 1 ? " and " : ", ")}<b>{seller.name}</b></span>)} may be the same seller.</Note>
      <div className="money-buttons">
        <Button small disabled={change.busy} onClick={() => change.run({ join: ids, name })}>Join as {name}</Button>
        <Button small look="quiet" onClick={() => setAt(at + 1)}>Use the other name</Button>
        <Button small look="quiet" disabled={change.busy} onClick={() => change.run({ apart: ids })}>{sellers.length === 2 ? "They are two sellers" : "They are different sellers"}</Button>
      </div>
    </div>
  );
}
