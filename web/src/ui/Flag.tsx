import "./CopyMarks.css";

import type { ReactNode } from "react";

/** Drawn on 24 x 16. A language without a flag of its own shows its letters instead of a wrong or a double flag. */
const FLAGS: Record<string, ReactNode> = {
  EN: (
    <>
      <path fill="#25397a" d="M0 0h24v16H0z" />
      <path stroke="#fff" strokeWidth="3.2" d="M0 0l24 16M24 0L0 16" />
      <path stroke="#cf2f3a" strokeWidth="1.3" d="M0 0l24 16M24 0L0 16" />
      <path stroke="#fff" strokeWidth="5.4" d="M12 0v16M0 8h24" />
      <path stroke="#cf2f3a" strokeWidth="3" d="M12 0v16M0 8h24" />
    </>
  ),
  DE: stripes("M0 0h24v5.34H0z", "#1b1b1f", "#d8332d", "M0 10.67h24V16H0z", "#f3c33b"),
  FR: stripes("M0 0h8v16H0z", "#2b459c", "#fff", "M16 0h8v16h-8z", "#d8333c"),
  IT: stripes("M0 0h8v16H0z", "#1f8a4c", "#fff", "M16 0h8v16h-8z", "#cf3440"),
  ES: (
    <>
      {stripes("M0 0h24v4H0z", "#c8323a", "#f4c33c", "M0 12h24v4H0z", "#c8323a")}
      <path fill="#a8332f" d="M6 6h3v3.2a1.5 1.5 0 01-3 0z" />
    </>
  ),
  PT: (
    <>
      <path fill="#d23a35" d="M0 0h24v16H0z" />
      <path fill="#23764a" d="M0 0h9.6v16H0z" />
      <circle cx="9.6" cy="8" r="3.4" fill="#f3cd45" />
      <path fill="#fff" stroke="#d23a35" d="M8.2 6.4h2.8v2.2a1.4 1.4 0 01-2.8 0z" />
    </>
  ),
  JP: (
    <>
      <path fill="#fff" d="M0 0h24v16H0z" />
      <circle cx="12" cy="8" r="4.6" fill="#cc2b40" />
    </>
  ),
  KR: (
    <>
      <path fill="#fff" d="M0 0h24v16H0z" />
      <path fill="#cf3140" d="M8.2 8a3.8 3.8 0 017.6 0z" />
      <path fill="#2b4b9b" d="M8.2 8a3.8 3.8 0 007.6 0z" />
      <path stroke="#1b1b1f" strokeWidth="1.5" d="M4 5.2l2-2.7M18 13.5l2-2.7M18 2.5l2 2.7M4 10.8l2 2.7" />
    </>
  ),
};

function stripes(first: string, firstColour: string, ground: string, last: string, lastColour: string): ReactNode {
  return (
    <>
      <path fill={ground} d="M0 0h24v16H0z" />
      <path fill={firstColour} d={first} />
      <path fill={lastColour} d={last} />
    </>
  );
}

/** Only for the eyes: whoever uses it says the name of the language. */
export function Flag({ language }: { language: string }) {
  const flag = FLAGS[language];
  if (!flag) return <span className="mark mark--word" aria-hidden="true">{language}</span>;
  return <svg className="flag" viewBox="0 0 24 16" fill="none" aria-hidden="true">{flag}</svg>;
}
