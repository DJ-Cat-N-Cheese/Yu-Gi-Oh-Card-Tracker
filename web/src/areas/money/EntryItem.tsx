import { Icon } from "../../ui/Icon";
import { Row, Thumb } from "../../ui/Row";
import type { Entry } from "./data";
import { EntryBody } from "./EntryBody";
import { useEntryPicture } from "./useEntryPicture";
import { detailOf, figureOf, titleOf } from "./words";

/** One entry of the list. It opens in its place, so the list around it stays where it is. */
export function EntryItem({ entry, open, onToggle, onForm }: { entry: Entry; open: boolean; onToggle: () => void; onForm: (open: boolean) => void }) {
  const { picture, icon } = useEntryPicture(entry.first?.item, entry.first?.image_id);
  const { facts, look } = detailOf(entry);
  const figure = figureOf(entry);
  return (
    <>
      <Row
        title={titleOf(entry)}
        detail={<span className="money-detail">{facts}{look && <>, <span className="money-look">{look}</span></>}</span>}
        before={<Thumb picture={picture} icon={icon} />}
        figure={figure.text && <span className={figure.look}>{figure.text}{figure.more && <small>{figure.more}</small>}</span>}
        actions={<span className={open ? "money-chevron money-chevron--open" : "money-chevron"}><Icon name="down" /></span>}
        onOpen={onToggle}
        expanded={open}
      />
      {open && <li className="money-open" data-opened><EntryBody id={entry.id} onGone={onToggle} onForm={onForm} /></li>}
    </>
  );
}
