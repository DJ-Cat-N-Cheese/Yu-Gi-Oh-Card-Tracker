/** What is seen of a picture. `x` and `y`: how far its centre is moved, as shares of the whole picture as it fits the window. */
export interface View {
  scale: number;
  x: number;
  y: number;
}
/** A place on the whole picture, as shares of its size, seen from its centre: -0.5 to 0.5. */
export interface Place {
  x: number;
  y: number;
}

export const WHOLE: View = { scale: 1, x: 0, y: 0 };
/** One press: the lines of small print can be read, and still some of the card around them is there. */
export const PRESSED = 3;
const BY_FINGER = 2.2; // more, and a set code only fits if its middle is pressed
const MOST = 8;

const within = (value: number, least: number, most: number): number => Math.min(most, Math.max(least, value));

/** Its edges come no further in than those of the whole picture. So the place that was pressed always stays under the pointer. */
function kept({ scale, x, y }: View): View {
  const room = (scale - 1) / 2;
  return { scale, x: within(x, -room, room), y: within(y, -room, room) };
}

/** Larger or smaller; what is seen at `at` stays there. */
export function zoomAt(view: View, scale: number, at: Place = { x: 0, y: 0 }): View {
  const next = within(scale, 1, MOST);
  if (next === 1) return WHOLE;
  const by = next / view.scale;
  return kept({ scale: next, x: at.x - (at.x - view.x) * by, y: at.y - (at.y - view.y) * by });
}

/** A press by finger: the place comes to the middle, as far as the edges allow, and a whole set code has room on a phone. */
export const nearTo = ({ x, y }: Place): View => kept({ scale: BY_FINGER, x: -x * BY_FINGER, y: -y * BY_FINGER });

export const movedBy = (view: View, x: number, y: number): View => (view.scale === 1 ? view : kept({ scale: view.scale, x: view.x + x, y: view.y + y }));
