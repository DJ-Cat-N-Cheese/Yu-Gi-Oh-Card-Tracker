import "../Row.css";
import "./Sortable.css";

import {
  closestCenter, DndContext, type DragEndEvent, DragOverlay, KeyboardSensor, MouseSensor, TouchSensor, useSensor, useSensors,
} from "@dnd-kit/core";
import { arrayMove, SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { type ReactNode, useState } from "react";
import { createPortal } from "react-dom";

import { IconButton } from "../Button";
import { Icon } from "../Icon";
import { signals } from "../signals";

export interface SortableItem {
  id: string;
  name: string;
}

interface SortableListProps<Item extends SortableItem> {
  label: string;
  items: Item[];
  /** The content of a row, without its handle. */
  render: (item: Item) => ReactNode;
  onMove: (items: Item[], moved: Item) => void;
}

/** Starts after 6 px with a mouse and after holding for 250 ms on touch, so that a swipe still scrolls. */
export function useDragSensors() {
  return useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 250, tolerance: 8 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );
}

/** Rows that can be put in another order: by dragging the handle, with the keyboard, or with up and down. */
export function SortableList<Item extends SortableItem>({ label, items, render, onMove }: SortableListProps<Item>) {
  const [lifted, setLifted] = useState<string>();
  const place = (id: string | number) => items.findIndex((item) => item.id === id);
  const nameOf = (id: string | number) => items[place(id)]?.name ?? "";
  const move = (from: number, to: number) => {
    const moved = items[from];
    if (moved && from !== to && to >= 0 && to < items.length) onMove(arrayMove(items, from, to), moved);
  };
  const liftedItem = items.find((item) => item.id === lifted);
  return (
    <DndContext
      sensors={useDragSensors()}
      collisionDetection={closestCenter}
      onDragStart={({ active }) => setLifted(String(active.id))}
      onDragCancel={() => setLifted(undefined)}
      onDragEnd={({ active, over }: DragEndEvent) => {
        setLifted(undefined);
        if (!over) return;
        signals.give("dropped");
        move(place(active.id), place(over.id));
      }}
      accessibility={{
        screenReaderInstructions: { draggable: "Press space to lift, the arrow keys to move, space again to put down, escape to cancel." },
        announcements: {
          onDragStart: ({ active }) => `${nameOf(active.id)} lifted, place ${place(active.id) + 1} of ${items.length}.`,
          onDragOver: ({ active, over }) => (over ? `${nameOf(active.id)}, place ${place(over.id) + 1} of ${items.length}.` : undefined),
          onDragEnd: ({ active, over }) => `${nameOf(active.id)} put down${over ? `, place ${place(over.id) + 1} of ${items.length}` : ""}.`,
          onDragCancel: ({ active }) => `${nameOf(active.id)} is back in its place.`,
        },
      }}
    >
      <SortableContext items={items} strategy={verticalListSortingStrategy}>
        <ul className="list" aria-label={label}>
          {items.map((item, index) => (
            <SortableRow key={item.id} item={item}>
              {render(item)}
              <IconButton icon="up" label={`Move ${item.name} up`} disabled={index === 0} onClick={() => move(index, index - 1)} />
              <IconButton icon="down" label={`Move ${item.name} down`} disabled={index === items.length - 1} onClick={() => move(index, index + 1)} />
            </SortableRow>
          ))}
        </ul>
      </SortableContext>
      {createPortal(<DragOverlay>{liftedItem && <div className="row lifted"><Icon name="grip" />{render(liftedItem)}</div>}</DragOverlay>, document.body)}
    </DndContext>
  );
}

function SortableRow({ item, children }: { item: SortableItem; children: ReactNode }) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({ id: item.id });
  return (
    <li ref={setNodeRef} className={isDragging ? "row dropslot" : "row"} style={{ transform: transform ? `translateY(${transform.y}px)` : undefined, transition }}>
      <button type="button" className="grip-handle" ref={setActivatorNodeRef} {...attributes} {...listeners} aria-label={`Move ${item.name}`}>
        <Icon name="grip" />
      </button>
      {children}
    </li>
  );
}
