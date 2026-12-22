import "./money.css";

import { useQuery } from "@tanstack/react-query";
import { useNavigate, useParams } from "react-router";

import { ApiError, messageOf } from "../../api/errors";
import { Button, ButtonLink } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { Loading } from "../../ui/Loading";
import { Empty, Page } from "../../ui/Page";
import { entryQuery } from "./data";
import { EntryBody } from "./EntryBody";
import { detailOf, figureOf, titleOf } from "./words";

/** One entry with an address of its own: for the card page, for links of sales, and for older bookmarks. */
export function Component() {
  const { orderId = "" } = useParams();
  const navigate = useNavigate();
  const { data: entry, error, refetch } = useQuery(entryQuery(orderId));
  const all = <ButtonLink to="/money/purchases"><Icon name="back" />All purchases</ButtonLink>;
  if (error && !entry) {
    const gone = error instanceof ApiError && error.status === 404;
    return (
      <Page title="Purchase" actions={all}>
        <Empty icon={gone ? "search" : "warning"} title={gone ? "This entry does not exist any more" : "This entry could not be loaded"} action={!gone && <Button look="main" onClick={() => void refetch()}>Try again</Button>}>
          {gone ? "It was deleted, or the link is not complete." : `Nothing is lost. ${messageOf(error)}`}
        </Empty>
      </Page>
    );
  }
  if (!entry) return <Page title="Purchase" actions={all}><Loading lines={5} label="Loading the entry" /></Page>;
  const { facts, look } = detailOf(entry);
  const { text, look: colour, more } = figureOf(entry);
  return (
    <Page title={titleOf(entry)} intro={<>{facts}{look && <>, <span className="money-look">{look}</span></>}</>} actions={all}>
      {text && <p className="money-large"><b className={colour}>{text}</b>{more && <small>{more}</small>}</p>}
      <EntryBody id={orderId} onGone={() => void navigate("/money/purchases", { replace: true })} />
    </Page>
  );
}
