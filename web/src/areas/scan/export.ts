import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { say } from "../../ui/say";

/** The cards of the session as a file. */
export async function exportSession(): Promise<void> {
  try {
    const content = await take(api.GET("/api/v1/scan/session/export"));
    const address = URL.createObjectURL(new Blob([JSON.stringify(content, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = address;
    link.download = `scan-session-${content.exported_at.slice(0, 10)}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(address), 10_000);
  } catch (error) {
    say(`Not exported. ${messageOf(error)}`, { bad: true });
  }
}
