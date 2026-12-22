import type { IconShape } from "../../ui/icons";

export const SOUND = {
  on: "M4 10v4h4l5 4V6l-5 4zM16.5 9a4.2 4.2 0 010 6M19 6.500a8 8 0 010 11",
  off: "M4 10v4h4l5 4V6l-5 4zM17 10l4 4M21 10l-4 4",
} satisfies Record<string, IconShape>;
export const PAUSE: IconShape = "M9 5v14M15 5v14";
