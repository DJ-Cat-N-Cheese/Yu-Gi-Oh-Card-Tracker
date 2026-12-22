import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useParams } from "react-router";

import { ApiError, messageOf } from "../../api/errors";
import { useLibrary } from "../../data/catalog";
import type { Library } from "../../data/library";
import { Button, ButtonLink } from "../../ui/Button";
import { LoadingRows } from "../../ui/Loading";
import { Empty, Page } from "../../ui/Page";
import { useArrived } from "../../ui/useArrived";
import { type Draft, draftQuery } from "./data";

/** The import in the address, and the catalog with the collection it goes to. Loading and failing look the same on all its pages. */
export function WithDraft({ title, children }: { title: string; children: (draft: Draft, library: Library | undefined) => ReactNode }) {
  const { importId = "" } = useParams();
  const { data: draft, error, refetch } = useQuery(draftQuery(importId));
  const { library, error: noLibrary } = useLibrary(draft?.options.collection ?? undefined);
  const arrived = useArrived(draft === undefined, library === undefined && noLibrary === null);
  if (draft && arrived && !(error instanceof ApiError && error.status === 404)) return children(draft, library);
  if (!error) return <Page title={title}><LoadingRows label="Loading the import" /></Page>;
  const gone = error instanceof ApiError && error.status === 404;
  return (
    <Page title={title}>
      <Empty
        icon={gone ? "file" : "warning"} title={gone ? "This import is not there any more" : "The import could not be loaded"}
        action={gone ? <ButtonLink look="main" to="/import">All imports</ButtonLink> : <Button look="main" onClick={() => void refetch()}>Try again</Button>}
      >
        {gone ? "It was discarded. What was saved from it is still in your collection." : `Nothing is lost. ${messageOf(error)}`}
      </Empty>
    </Page>
  );
}
