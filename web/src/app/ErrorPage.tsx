import { useEffect } from "react";
import { useRouteError } from "react-router";

import { checkConnection, onConnectionRestored } from "../api/connection";
import { ApiError, ConnectionError } from "../api/errors";
import { Button, ButtonLink } from "../ui/Button";
import { Empty, Page } from "../ui/Page";

export function NotFound() {
  return (
    <Page title="Page not found">
      <Empty icon="search" title="There is nothing at this address" action={<ButtonLink to="/">Go to Home</ButtonLink>}>
        It may have been moved, renamed or deleted.
      </Empty>
    </Page>
  );
}

/** Instead of a page that failed. The menu stays, so every other page can still be opened. */
export function ErrorPage() {
  const error = useRouteError();
  useEffect(() => console.error(error), [error]);
  useEffect(() => {
    if (!isMissingFile(error)) return;
    void checkConnection();
    return onConnectionRestored(() => window.location.reload()); // a browser never asks twice for a failed module
  }, [error]);
  const { title, text } = explain(error);
  return (
    <Page title={title}>
      <Empty icon="warning" title={text} action={<Button look="main" onClick={() => window.location.reload()}>Reload the page</Button>}>
        Your collection is not affected.
      </Empty>
    </Page>
  );
}

/** Each page is its own file. It is missing without a connection, and after an update for a page that was open before. */
function isMissingFile(error: unknown): boolean {
  return error instanceof TypeError && /module|import/i.test(error.message);
}

function explain(error: unknown): { title: string; text: string } {
  if (isMissingFile(error)) {
    return { title: "This page could not be loaded", text: "OpenYuGi was updated, or the connection was lost" };
  }
  const text = error instanceof ApiError || error instanceof ConnectionError ? error.message : "Something went wrong on this page";
  return { title: "This page does not work right now", text };
}
