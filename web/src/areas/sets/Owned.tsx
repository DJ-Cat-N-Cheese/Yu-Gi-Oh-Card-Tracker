import { percentOwned } from "../../data/query/sets";
import { Icon } from "../../ui/Icon";

/** How much of a set is owned. */
export function Owned({ owned, total, unit, exact = false }: { owned: number; total: number; unit: string; exact?: boolean }) {
  const percent = percentOwned({ owned, total });
  const words = `${owned.toLocaleString("en-US")} of ${total.toLocaleString("en-US")} ${unit} owned`;
  return (
    <>
      <progress className="sets-bar-line" aria-label={words} max={100} value={percent} />
      <span className={percent === 100 ? "sets-done" : undefined} data-tip={words}>
        {percent === 100 && <Icon name="check" />}
        {exact && <span><b>{owned.toLocaleString("en-US")} / {total.toLocaleString("en-US")}</b></span>} {percent} %
      </span>
    </>
  );
}
