import { useGuestAtLogo } from "../ui/guest/useGuest";
import { HistoryWarning } from "./HistoryWarning";

/** What the frame does besides, and nobody waits for: not in the first load. */
export function AfterStart() {
  useGuestAtLogo();
  return <HistoryWarning />;
}
