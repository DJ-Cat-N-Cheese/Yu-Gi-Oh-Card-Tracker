import { useGuestAtLogo } from "../ui/guest/useGuest";
import { HistoryWarning } from "./HistoryWarning";

/** What the frame has besides, and nobody waits for: not in the first load. */
export function AfterStart() {
  useGuestAtLogo();
  return <HistoryWarning />;
}
