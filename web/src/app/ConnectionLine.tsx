import { useConnectionLost, useServerWords } from "../api/connection";

/** Always in the page, so that screen readers notice when the text changes. */
export function ConnectionLine() {
  const lost = useConnectionLost();
  const words = useServerWords();
  return (
    <div className="connection" role="status">
      {lost && (
        <>
          <span className="spin" aria-hidden="true" />
          {words ?? "Connection lost, trying again"}
        </>
      )}
    </div>
  );
}
