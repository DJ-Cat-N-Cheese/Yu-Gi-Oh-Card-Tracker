let last: HTMLElement | undefined;

/**
 * The picture (`.art`) in this link grows into the page it opens, and back. On that page the picture has the class
 * `grown`. There is one at a time, or the browser leaves the movement out.
 */
export function growFrom(link: Element): void {
  if (last) last.style.viewTransitionName = "";
  last = link.querySelector<HTMLElement>(".art") ?? undefined;
  if (last) last.style.viewTransitionName = "card";
}
