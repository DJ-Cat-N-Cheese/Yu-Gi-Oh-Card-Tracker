import { useEffect, useState } from "react";

const AGAIN_MS = 65_000; // the server asks a site that does not answer again after a minute
const TRIES = 5;

/** Which picture could not be loaded, and how to say so. It is asked for again a few times: once it is there the answer is `undefined`,
 * and it shows without a reload. */
export function useFailedPicture(): [string | undefined, (address: string) => void] {
  const [failed, setFailed] = useState<string>();
  useEffect(() => {
    if (failed === undefined) return;
    let tries = 0;
    const timer = setInterval(() => {
      const picture = new Image(); // aside, so that nothing flickers
      picture.addEventListener("load", () => setFailed((now) => (now === failed ? undefined : now)));
      picture.src = failed;
      tries += 1;
      if (tries === TRIES) clearInterval(timer);
    }, AGAIN_MS);
    return () => clearInterval(timer);
  }, [failed]);
  return [failed, setFailed];
}
