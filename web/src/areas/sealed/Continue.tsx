import { useNavigate } from "react-router";

import { type Opening, openingAddress, useScanInto } from "../../data/openings";
import { Button, ButtonLink } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { packText } from "./words";

/** Cards go into this product from now on, on every device, and the camera opens. */
export function Continue({ opening, main = false }: { opening: Opening; main?: boolean }) {
  const go = useNavigate();
  const into = useScanInto(() => void go("/scan"));
  const next = packText(opening);
  const look = main ? { look: "main" as const } : {};
  if (!next) return <ButtonLink {...look} to={openingAddress(opening.id)}>See the result</ButtonLink>;
  return (
    <>
      <Button {...look} busy={into.busy} onClick={() => into.run(opening.id)}><Icon name="camera" />{opening.cards.recorded > 0 ? "Continue" : "Scan"} {next}</Button>
      <NotSavedNote change={into} />
    </>
  );
}
