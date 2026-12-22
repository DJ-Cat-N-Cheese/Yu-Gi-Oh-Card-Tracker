/** Icon outlines on a 24 x 24 grid, drawn as lines. One that only one area needs stands in that area's `icons.ts`. */
export const ICONS = {
  home: "M4 11l8-7 8 7v9h-5v-6H9v6H4z",
  cards: "M8 4h11v15H8zM5 7v14h11",
  plus: "M12 5v14M5 12h14",
  decks: "M4 7l8-4 8 4-8 4zM4 12l8 4 8-4M4 17l8 4 8-4",
  money: "M4 19V9M10 19V5M16 19v-7M21 19H3",
  history: "M12 21a9 9 0 100-18 9 9 0 000 18zM12 7v5l3 2",
  system: "M4 7h10M18 7h2M4 17h2M10 17h10M16 5v4M8 15v4",
  camera: "M4 8h3l2-3h6l2 3h3v11H4zM12 16a3.2 3.2 0 100-6.4 3.2 3.2 0 000 6.4z",
  search: "M11 18a7 7 0 100-14 7 7 0 000 14zM20 20l-4-4",
  more: "M5 12h.01M12 12h.01M19 12h.01",
  close: "M6 6l12 12M18 6L6 18",
  back: "M15 6l-6 6 6 6",
  forward: "M9 6l6 6-6 6",
  up: "M7 14l5-5 5 5",
  down: "M7 10l5 5 5-5",
  minus: "M5 12h14",
  grip: "M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01",
  check: "M5 12l5 5 9-10",
  warning: "M12 4l9 16H3zM12 10v4M12 17h.01",
  info: "M12 21a9 9 0 100-18 9 9 0 000 18zM12 11v5M12 8h.01",
  eye: "M3 12s3-6 9-6 9 6 9 6-3 6-9 6-9-6-9-6zM12 14a2 2 0 100-4 2 2 0 000 4z",
  signOut: "M10 4H5v16h5M14 8l4 4-4 4M18 12H9",
  sealed: "M4 8l8-4 8 4v9l-8 4-8-4zM4 8l8 4 8-4M12 12v9",
  sets: "M6 3h12v18H6zM6 7h12M6 17h12",
  file: "M6 3h8l4 4v14H6zM14 3v4h4",
  play: "M8 5l11 7-11 7z",
  tag: "M4 4h8l8 8-8 8-8-8zM8 8h.01",
  refresh: "M5 12a7 7 0 0112-5l2 2M19 12a7 7 0 01-12 5l-2-2M19 5v4h-4M5 19v-4h4",
  edit: "M4 20l1-5L16 4l4 4L9 19z",
} as const;

export type IconName = keyof typeof ICONS;
/** One of these, or the outline itself. */
export type IconShape = IconName | `M${string}`;
