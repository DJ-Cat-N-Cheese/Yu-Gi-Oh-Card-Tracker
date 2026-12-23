import { useState } from "react";

import { Button } from "../Button";

const ZOOMS = [1, 2, 4];
/** The own card, as large as somebody wants it. */
export function Zoom({ address }: { address: string }) {
  const [zoom, setZoom] = useState(1);
  return (
    <>
      <div className="review-zoom">{/* oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- it scrolls */}
        <div tabIndex={0} role="group" aria-label="Picture"><img src={address} alt="Your card, as it was scanned" style={{ width: `${zoom * 100}%` }} /></div>
      </div>
      <Chooser zoom={zoom} onZoom={setZoom} />
    </>
  );
}

function Chooser({ zoom, onZoom }: { zoom: number; onZoom: (zoom: number) => void }) {
  return <div className="review-zooms" role="group" aria-label="Size">{ZOOMS.map((size) => <Button key={size} small aria-pressed={size === zoom} onClick={() => onZoom(size)}>{size}×</Button>)}</div>;
}
