import { ICONS, type IconName, type IconShape } from "./icons";

const known = (name: IconShape): name is IconName => name in ICONS;

/** Always next to a word, or inside a control that has a name of its own. */
export function Icon({ name }: { name: IconShape }) {
  return (
    <svg className={known(name) ? `icon icon--${name}` : "icon"} viewBox="0 0 24 24" aria-hidden="true">
      <path d={known(name) ? ICONS[name] : name} />
    </svg>
  );
}
