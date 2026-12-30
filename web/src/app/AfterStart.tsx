import { useEffect } from "react";

import { errorFacts, note } from "../api/report";
import { sendKeptPictures } from "../areas/scan";
import { useGuestAtLogo } from "../ui/guest/useGuest";
import { HistoryWarning } from "./HistoryWarning";

const onError = (event: ErrorEvent) => note("page-error", errorFacts(event.error));
const onRejected = (event: PromiseRejectionEvent) => note("page-error", errorFacts(event.reason));

function noteErrors(): () => void {
  window.addEventListener("error", onError);
  window.addEventListener("unhandledrejection", onRejected);
  void import("../api/reportSender"); // while the server is there
  return () => {
    window.removeEventListener("error", onError);
    window.removeEventListener("unhandledrejection", onRejected);
  };
}

/** What the frame does besides, and nobody waits for: not in the first load. */
export function AfterStart() {
  useGuestAtLogo();
  useEffect(sendKeptPictures, []);
  useEffect(noteErrors, []);
  return <HistoryWarning />;
}
