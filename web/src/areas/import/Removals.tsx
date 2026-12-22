import { useInfiniteQuery } from "@tanstack/react-query";

import { messageOf } from "../../api/errors";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { List, Row } from "../../ui/Row";
import { removalsQuery } from "./data";
import { copies, number } from "./words";

/** Every copy that will be gone, also those that no row of the file names. */
export function Removals({ id, open, onClose }: { id: string; open: boolean; onClose: () => void }) {
  return <Dialog open={open} onClose={onClose} title="What goes" wide actions={<Button onClick={onClose}>Close</Button>}><Stacks id={id} /></Dialog>;
}

function Stacks({ id }: { id: string }) {
  const { data, error, refetch, hasNextPage, isFetchingNextPage, fetchNextPage } = useInfiniteQuery(removalsQuery(id));
  if (error && !data) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>;
  if (!data) return <LoadingRows label="Loading what goes" />;
  const stacks = data.pages.flatMap((page) => page.stacks);
  const { total = 0, copies: gone = 0 } = data.pages[0] ?? {};
  return (
    <div className="import-form">
      <p>{copies(gone)}</p>
      <List label="What goes">
        {stacks.map((stack) => (
          <Row
            key={[stack.card_id, stack.variant_id, stack.condition, stack.language, stack.first_edition, stack.storage].join("|")}
            title={stack.name}
            detail={[stack.set_code, stack.rarity, stack.language, stack.condition, stack.first_edition && "1st Edition", stack.storage ?? "No storage"].filter(Boolean).join(", ")}
            figure={`${number(stack.before)} to ${number(stack.after)}`}
          />
        ))}
      </List>
      {hasNextPage && <Button busy={isFetchingNextPage} onClick={() => void fetchNextPage()}>Show more, {number(total - stacks.length)} left</Button>}
    </div>
  );
}
