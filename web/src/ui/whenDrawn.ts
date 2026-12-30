/**
 * Runs once the picture of what has changed is drawn: a slow device takes long for that, and nobody has seen it sooner.
 * Returns a way to call it off.
 */
export function whenDrawn(run: () => void): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const frame = requestAnimationFrame(() => (timer = setTimeout(run)));
  return () => {
    cancelAnimationFrame(frame);
    clearTimeout(timer);
  };
}
