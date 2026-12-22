import "./Board.css";

import {
  type Announcements, type CollisionDetection, DndContext, type DragEndEvent, DragOverlay, KeyboardSensor, MouseSensor, pointerWithin, rectIntersection, TouchSensor,
  useDraggable, useDroppable, useSensor, useSensors,
} from "@dnd-kit/core";
import { sortableKeyboardCoordinates } from "@dnd-kit/sortable";
import { type ComponentProps, type ReactNode, useState } from "react";
import { createPortal } from "react-dom";

/** Where a card is put down: in an area, before one of its cards or at the end. */
export interface Drop {
  area: string;
  before: string | undefined;
}

interface CardInfo {
  name: string;
  picture: ReactNode;
}

const AREA = "area:";
/** A card in the hand lies over a card and over its area; the card says more. */
const cardFirst: CollisionDetection = (args) => {
  const found = args.pointerCoordinates ? pointerWithin(args) : rectIntersection(args);
  return found.toSorted((a, b) => Number(String(a.id).startsWith(AREA)) - Number(String(b.id).startsWith(AREA)));
};

const target = (over: DragEndEvent["over"]): Drop | undefined => {
  const area = over?.data.current?.["area"] as string | undefined;
  return over && area !== undefined ? { area, before: String(over.id).startsWith(AREA) ? undefined : String(over.id) } : undefined;
};

/**
 * Cards that can be dragged between areas and to another place in one. With the mouse from 6 px on, with a finger after
 * 250 ms, with the keyboard by Space and the arrows. Never the only way: the same must be possible with a button.
 */
export function Board({ onDrop, areaName, keyboard = true, children }: {
  onDrop: (card: string, to: Drop | undefined) => void;
  areaName: (area: string) => string;
  /** Off where Space does something else. */
  keyboard?: boolean;
  children: ReactNode;
}) {
  const [lifted, setLifted] = useState<CardInfo>();
  const sensors = useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 250, tolerance: 8 } }),
    // Enter opens the card, so only Space lifts it.
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates, keyboardCodes: { start: keyboard ? ["Space"] : [], cancel: ["Escape"], end: ["Space", "Enter"] } }),
  );
  const nameOf = (active: DragEndEvent["active"]) => (active.data.current as CardInfo | undefined)?.name ?? "The card";
  const announcements: Announcements = {
    onDragStart: ({ active }) => `${nameOf(active)} lifted.`,
    onDragOver: ({ active, over }) => {
      const to = target(over);
      return `${nameOf(active)}, ${to ? `over ${areaName(to.area)}` : "outside"}.`;
    },
    onDragEnd: ({ active, over }) => {
      const to = target(over);
      return `${nameOf(active)} ${to ? `put down in ${areaName(to.area)}` : "is outside"}.`;
    },
    onDragCancel: ({ active }) => `${nameOf(active)} is back in its place.`,
  };
  return (
    <DndContext
      sensors={sensors}
      collisionDetection={cardFirst}
      onDragStart={({ active }) => setLifted(active.data.current as CardInfo)}
      onDragCancel={() => setLifted(undefined)}
      onDragEnd={({ active, over }) => {
        setLifted(undefined);
        if (over?.id !== active.id) onDrop(String(active.id), target(over));
      }}
      accessibility={{ announcements, screenReaderInstructions: { draggable: !keyboard ? "" : "Press space to lift, the arrow keys to move, space again to put down, escape to cancel." } }}
    >
      {children}
      {createPortal(<DragOverlay>{lifted && <div className="board-overlay">{lifted.picture}</div>}</DragOverlay>, document.body)}
    </DndContext>
  );
}

/** `as="div"`: a place for one card instead of a list. */
export function BoardArea({ area, as: Tag = "ul", className = "", children, ...rest }: { area: string; as?: "ul" | "div" } & Pick<ComponentProps<"ul">, "className" | "children" | "role" | "aria-label">) {
  const { setNodeRef, isOver } = useDroppable({ id: AREA + area, data: { area } });
  return <Tag {...rest} ref={setNodeRef} className={isOver ? `${className} board-area--over` : className}>{children}</Tag>;
}

interface BoardCardProps {
  id: string;
  /** Where it lies. Without one it can only be taken from here, as from a list of search results. */
  area?: string;
  name: string;
  /** What is seen in the hand. */
  picture: ReactNode;
  as?: "li" | "div";
  className?: string;
  /** Gets what makes the card itself, usually a button, liftable. */
  children: (lift: Record<string, unknown>) => ReactNode;
}

export function BoardCard({ id, area, name, picture, as: Tag = "li", className = "", children }: BoardCardProps) {
  const data = { name, picture, area };
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({ id, data });
  const { setNodeRef: setPlace, isOver } = useDroppable({ id, data, disabled: area === undefined });
  const classes = ["board-card", isDragging && "board-card--lifted", isOver && !isDragging && "board-card--over", className].filter(Boolean).join(" ");
  const { role: _, "aria-disabled": __, tabIndex: ___, ...described } = attributes;
  return (
    <Tag
      className={classes}
      ref={(element: HTMLElement | null) => {
        setNodeRef(element);
        setPlace(element);
      }}
    >
      {children({ ...described, ...listeners })}
    </Tag>
  );
}
