import type { MouseEventHandler } from "react";

import animal from "./logo/animal-small.svg";
import name from "./logo/name.svg";
import signIn from "./logo/sign-in.svg";

/** animal: the Cardmadillo alone, for 25 to 99 px. name: with the name. large: both, drawn for 450 px and more. */
const DRAWINGS = { animal, name, large: signIn };

/** `alt` is empty where the name stands next to it. `onClick` only for what nobody misses without a mouse. Loaded only where it can be seen. */
export function Logo({ kind, alt = "OpenYuGi", className, onClick }: { kind: keyof typeof DRAWINGS; alt?: string; className?: string; onClick?: MouseEventHandler }) {
  // oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/click-events-have-key-events -- see above
  return <img src={DRAWINGS[kind]} alt={alt} className={className} onClick={onClick} loading={kind === "large" ? "lazy" : "eager"} />;
}
