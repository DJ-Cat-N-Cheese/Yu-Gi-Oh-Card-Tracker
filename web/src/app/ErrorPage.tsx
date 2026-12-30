import { useEffect } from "react";
import { useRouteError } from "react-router";

import { checkConnection, isConnectionLost, onConnectionRestored } from "../api/connection";
import { ApiError, ConnectionError } from "../api/errors";
import { errorFacts, note } from "../api/report";
import { Button, ButtonLink } from "../ui/Button";
import { Empty, Page } from "../ui/Page";
import { reloadPage } from "../ui/reloadPage";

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
  useEffect(() => note("page-error", errorFacts(error)), [error]);
  useEffect(() => {
    if (!isMissingFile(error)) return;
    // A browser never asks twice for a failed module.
    void checkConnection().then(() => !isConnectionLost() && reloadOnce());
    return onConnectionRestored(() => void reloadPage());
  }, [error]);
  const { title, text } = explain(error);
  return (
    <Page title={title}>
      <Empty icon="warning" title={text} action={<Button look="main" onClick={() => void reloadPage()}>Reload the page</Button>}>
        Your collection is not affected.
      </Empty>
    </Page>
  );
}

const RELOADED = "openyugi-reloaded";

/** The server is there, so the file is new or the browser wrong about it. If it is missing again, somebody has to look. */
function reloadOnce(): void {
  try {
    // Once for each page of each version, however long the loading takes.
    const missing = `${document.querySelector<HTMLScriptElement>("script[type=module]")?.src} ${window.location.pathname}`;
    if (sessionStorage.getItem(RELOADED) === missing) return;
    sessionStorage.setItem(RELOADED, missing);
  } catch {
    return; // nothing would end it
  }
  void reloadPage();
}

/** Each page is its own file. It is missing without a connection, and after an update for a page that was open before. */
function isMissingFile(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  return (error instanceof TypeError && /module|import/i.test(error.message)) || error.message.startsWith("Unable to preload CSS"); // from Vite
}

function explain(error: unknown): { title: string; text: string } {
  if (isMissingFile(error)) {
    return { title: "This page could not be loaded", text: "OpenYuGi was updated, or the connection was lost" };
  }
  const text = error instanceof ApiError || error instanceof ConnectionError ? error.message : "Something went wrong on this page";
  return { title: "This page does not work right now", text };
}
