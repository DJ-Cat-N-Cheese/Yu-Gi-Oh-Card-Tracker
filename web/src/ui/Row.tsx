import "./Row.css";

import type { HTMLAttributes, ReactNode } from "react";
import { Link } from "./Link";

import { Icon } from "./Icon";
import type { IconShape } from "./icons";
import { Tick } from "./Field";
import { cardOfAddress } from "./summary/card";
import { useFailedPictures } from "./failedPicture";

/** A small picture, or an icon where there is none or it cannot be loaded. */
export function Thumb({ picture, icon = "cards" }: { picture?: string | undefined; icon?: IconShape }) {
  const [failed, fail] = useFailedPictures();
  return picture && !failed.has(picture) ? <img className="thumb" src={picture} alt="" loading="lazy" decoding="async" onError={() => fail(picture)} /> : <span className="thumb"><Icon name={icon} /></span>;
}

export function List({ label, children }: { label?: string; children: ReactNode }) {
  return <ul className="list" aria-label={label}>{children}</ul>;
}

interface RowProps {
  title: ReactNode;
  detail?: ReactNode;
  before?: ReactNode;
  /** A number or price at the end, in line with the other rows. */
  figure?: ReactNode;
  /** Buttons at the end. They work besides the link of the row. */
  actions?: ReactNode;
  /** The whole row leads there, or does this. */
  to?: string;
  onOpen?: () => void;
  /** `onOpen` shows more in place, below the row: whether it is there now. */
  expanded?: boolean | undefined;
  /** In words what the marks of the row mean, for the keyboard. */
  tip?: string | undefined;
  /** With a tick box in front; `name` is what it is called. Without `to` and `onOpen` the whole row ticks it. */
  select?: { name: string; checked: boolean; some?: boolean; onChange: (checked: boolean) => void } | undefined;
  /** The address of the card for its summary, where the row does not lead there. */
  card?: string | undefined;
  /** What else the mouse does on the whole row, e.g. a right click. Never the only way. */
  mouse?: Pick<HTMLAttributes<HTMLElement>, "onContextMenu" | "onPointerDownCapture">;
  /** marked: will be removed. new: just came in; the word stays. here: a link led to this one. joined: another line turned out to be this one; it lights up once. */
  state?: "marked" | "new" | "here" | "joined" | undefined;
}

/** One line of a list. The link is the title, but the whole row can be pressed. */
export function Row({ title, detail, before, figure, actions, to, onOpen, expanded, tip, select, card, mouse, state }: RowProps) {
  const name = <b>{title}</b>;
  const ticks = select !== undefined && to === undefined && !onOpen;
  return (
    // oxlint-disable-next-line jsx-a11y/no-redundant-roles -- in a long list the row stands in a part without a role
    <li role="listitem" className={["row", state && `row--${state}`, ticks && "row--ticks"].filter(Boolean).join(" ")} data-tip={tip} data-card={cardOfAddress(card ?? to ?? "")} {...mouse}>
      {select && <Tick {...select} />}
      {before}
      <span className="txt">
        {to !== undefined ? <Link className="row-link" to={to}>{name}</Link>
          : onOpen ? <button type="button" className="row-link" aria-expanded={expanded} onClick={onOpen}>{name}</button> : name}
        {detail && <small>{detail}</small>}
        {state === "new" && <span className="row-new">New</span>}
        {state === "here" && <span className="sr">, this is the one</span>}
        {state === "marked" && <span className="sr">, will be removed</span>}
      </span>
      {figure && <span className="num">{figure}</span>}
      {actions}
    </li>
  );
}
