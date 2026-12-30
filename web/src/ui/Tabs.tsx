import "./Tabs.css";

import { Tabs as Base } from "@base-ui/react/tabs";
import type { ReactNode } from "react";

interface TabsProps<Value extends string> {
  label: string;
  value: Value;
  onChange: (value: Value) => void;
  tabs: readonly { value: Value; label: ReactNode; content: ReactNode }[];
  /** The content takes no press, for a moment after it switched by itself. */
  inert?: boolean;
}

/** Parts of one page. Arrow keys move between the tabs, the content follows. */
export function Tabs<Value extends string>({ label, value, onChange, tabs, inert }: TabsProps<Value>) {
  return (
    <Base.Root value={value} onValueChange={(next: Value) => onChange(next)} className="tabs-root">
      <Base.List className="tabs" aria-label={label} activateOnFocus>
        {tabs.map((tab) => <Base.Tab key={tab.value} value={tab.value} className="tab">{tab.label}</Base.Tab>)}
      </Base.List>
      {/* `inert` only when it is so: an `inert={undefined}` would take it from the panel that is on its way out. */}
      {tabs.map((tab) => <Base.Panel key={tab.value} value={tab.value} className="tab-panel" {...(inert && { inert })}>{tab.content}</Base.Panel>)}
    </Base.Root>
  );
}
