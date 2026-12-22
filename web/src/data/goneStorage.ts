import { useState } from "react";

/**
 * The storage chosen for new copies, if it was there on this page and is not any more: deleted here or on another device.
 * One that was never there belongs to another collection, and says nothing. `storages`: undefined while they load.
 */
export function useGoneStorage(file: string | null | undefined, storages: readonly { name: string }[] | undefined, chosen: string | null): string | undefined {
  const [known, setKnown] = useState<{ file: string; chosen: string }>();
  const isThere = storages?.some(({ name }) => name === chosen);
  const isSame = known?.file === file && known?.chosen === chosen;
  if (isThere && !isSame && file && chosen) setKnown({ file, chosen });
  return isSame && isThere === false ? known?.chosen : undefined;
}
