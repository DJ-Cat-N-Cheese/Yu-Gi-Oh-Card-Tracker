import { useEffect } from "react";
import { useLocation } from "react-router";

import { sendKeptPictures } from "../areas/scan";
import { rememberCard } from "../data/recent";
import { useGuestAtLogo } from "../ui/guest/useGuest";
import { HistoryWarning } from "./HistoryWarning";

/** What the frame does besides, and nobody waits for: not in the first load. */
export function AfterStart() {
  const { pathname } = useLocation();
  useEffect(() => {
    const card = /^\/cards\/(\d+)$/.exec(pathname);
    if (card) rememberCard(Number(card[1]));
  }, [pathname]);
  useGuestAtLogo();
  useEffect(sendKeptPictures, []);
  return <HistoryWarning />;
}
