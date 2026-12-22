import "./overlays/search.css";

import { Autocomplete } from "@base-ui/react/autocomplete";

import { Icon } from "./Icon";
import type { IconShape } from "./icons";

export interface SearchItem {
  key: string;
  label: string;
  detail?: string | undefined;
  picture?: string | undefined;
  icon?: IconShape | undefined;
  /** Where it leads. Without it the page does something else with it. */
  to?: string | undefined;
}
export interface SearchGroup {
  label: string;
  items: SearchItem[];
}

interface SearchListProps {
  label: string;
  text: string;
  onText: (text: string) => void;
  groups: SearchGroup[];
  /** Instead of results: nothing found, still loading. */
  status: string | undefined;
  onChoose: (item: SearchItem) => void;
}

/** A search field with its results below: arrows move, Enter opens the first or the marked one. */
export function SearchList({ label, text, onText, groups, status, onChoose }: SearchListProps) {
  return (
    <Autocomplete.Root
      inline
      open
      mode="none"
      autoHighlight="always"
      keepHighlight
      items={groups}
      value={text}
      itemToStringValue={(item: SearchItem) => item.label}
      onValueChange={(value, { reason }) => {
        if (reason !== "item-press") onText(value);
      }}
    >
      <label className="input input--search search-field">
        <Icon name="search" />
        {/* oxlint-disable-next-line jsx-a11y/no-autofocus -- the window was opened to type here */}
        <Autocomplete.Input aria-label={label} placeholder={label} autoFocus autoCapitalize="none" autoCorrect="off" spellCheck={false} enterKeyHint="go" />
      </label>
      <Autocomplete.Status className="search-status">{status}</Autocomplete.Status>
      <Autocomplete.List className="search-list">
        {(group: SearchGroup) => (
          <Autocomplete.Group key={group.label} items={group.items}>
            <Autocomplete.GroupLabel className="search-group">{group.label}</Autocomplete.GroupLabel>
            <Autocomplete.Collection>
              {(item: SearchItem) => (
                <Autocomplete.Item key={item.key} value={item} className="search-item" onClick={() => onChoose(item)}>
                  {item.picture ? <img className="thumb" src={item.picture} alt="" loading="lazy" /> : <span className="thumb">{item.icon && <Icon name={item.icon} />}</span>}
                  <span className="txt">
                    <b>{item.label}</b>
                    {item.detail && <small>{item.detail}</small>}
                  </span>
                </Autocomplete.Item>
              )}
            </Autocomplete.Collection>
          </Autocomplete.Group>
        )}
      </Autocomplete.List>
    </Autocomplete.Root>
  );
}
