import "./Places.css";

import { DndContext, DragOverlay, MouseSensor, pointerWithin, TouchSensor, useDraggable, useDroppable, useSensor, useSensors } from "@dnd-kit/core";
import { type ReactNode, useState } from "react";
import { createPortal } from "react-dom";

import { signals } from "../signals";
import { useLetGo } from "./letGo";

interface PlacesProps {
  /** What is under the finger while something is lifted. */
  lifted: (item: string) => ReactNode;
  onDrop: (item: string, place: string) => void;
  /** Resting on a place while something is lifted, e.g. on "Next page". */
  onRest?: (place: string) => void;
  children: ReactNode;
}

const REST_MS = 600;
let resting: ReturnType<typeof setTimeout> | undefined;

const swallow = (event: Event) => {
  event.preventDefault();
  event.stopPropagation();
};
/** A click ends a drag with the mouse. On a link it would open the page. */
function swallowClick(): void {
  window.addEventListener("click", swallow, { capture: true, once: true });
  setTimeout(() => window.removeEventListener("click", swallow, true));
}

/**
 * Around cards that can be put somewhere else: `useDrag` for a card, `useDrop` for a place. The mouse lifts after 6 px,
 * a finger after holding for 250 ms, so a swipe still scrolls. An extra: the page must offer the same with buttons,
 * which is also the way for keyboard and screen reader.
 */
export function Places({ lifted, onDrop, onRest, children }: PlacesProps) {
  const [item, setItem] = useState<string>();
  const sensors = useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 250, tolerance: 8 } }),
  );
  const end = () => {
    clearTimeout(resting);
    setItem(undefined);
    swallowClick();
  };
  const put = (from: string, place: string | undefined) => {
    end();
    if (place === undefined) return;
    signals.give("dropped");
    onDrop(from, place);
  };
  const letGo = useLetGo((from, place) => put(from, place?.dataset.place));
  return (
    <DndContext
      sensors={sensors}
      collisionDetection={pointerWithin}
      onDragStart={({ active, activatorEvent }) => {
        setItem(String(active.id));
        letGo.begin(String(active.id), activatorEvent);
      }}
      onDragOver={({ over }) => {
        clearTimeout(resting);
        if (over && onRest) resting = setTimeout(() => onRest(String(over.id)), REST_MS);
      }}
      onDragCancel={() => {
        letGo.end();
        end();
      }}
      onDragEnd={({ active, over }) => letGo.end() && put(String(active.id), over ? String(over.id) : undefined)}
      accessibility={{ screenReaderInstructions: { draggable: "" }, announcements: SILENT }}
    >
      {children}
      {createPortal(<DragOverlay dropAnimation={null}>{item !== undefined && <div className="places-lifted">{lifted(item)}</div>}</DragOverlay>, document.body)}
    </DndContext>
  );
}

const SILENT = { onDragStart: () => undefined, onDragOver: () => undefined, onDragEnd: () => undefined, onDragCancel: () => undefined };

/** For the element that can be lifted: `<li {...useDrag(key)}>`. Without a key it stays where it is. */
export function useDrag(item: string | undefined) {
  const { setNodeRef, listeners, isDragging } = useDraggable({ id: item ?? "", disabled: item === undefined });
  return item === undefined ? {} : { ref: setNodeRef, ...listeners, "data-lift": isDragging ? "away" : "" };
}

/** For the element it can be put on. */
export function useDrop(place: string, disabled = false) {
  const { setNodeRef, isOver } = useDroppable({ id: place, disabled });
  return { ref: setNodeRef, "data-over": isOver || undefined, "data-place": disabled ? undefined : place };
}
