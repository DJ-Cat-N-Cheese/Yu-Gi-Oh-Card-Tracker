import mark from "./logo/mark.svg";
import wordmark from "./logo/wordmark.svg";

/** The sign alone, or with the name. `alt` is empty where the name stands next to it. */
export function Logo({ kind, alt = "OpenYuGi", className }: { kind: "mark" | "wordmark"; alt?: string; className?: string }) {
  return <img src={kind === "mark" ? mark : wordmark} alt={alt} className={className} />;
}
