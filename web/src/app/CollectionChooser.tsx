import { collectionName, useOpenCollection } from "../data/openCollection";
import { MenuButton, type MenuEntry } from "../ui/Menu";

/** Which collection is open, for every page. */
export function CollectionChooser() {
  const { file, files, choose } = useOpenCollection();
  if (!file || !files) return null;
  const name = collectionName(file);
  const entries: MenuEntry[] = files.map((other) => ({
    label: collectionName(other),
    checked: other === file,
    onSelect: () => {
      if (other !== file) choose(other);
    },
  }));
  return (
    <div className="chooser">
      <MenuButton label={`Collection: ${name}`} entries={entries}>
        <span className="chooser-name">{name}</span>
      </MenuButton>
    </div>
  );
}
