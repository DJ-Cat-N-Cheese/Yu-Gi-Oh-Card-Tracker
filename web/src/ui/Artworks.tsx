import "./Artworks.css";

import { cardPicture } from "../data/addresses";

/** Which artwork a card shows, chosen by its picture. Nothing for a card with only one. */
export function Artworks({ images, value, onChange }: { images: readonly number[]; value: number | null; onChange: (image: number) => void }) {
  if (images.length < 2) return null;
  return (
    <div className="artworks" role="group" aria-label="Artwork">
      {images.map((image, index) => (
        <button key={image} type="button" aria-pressed={image === value} aria-label={`Artwork ${index + 1}`} onClick={() => onChange(image)}>
          <img src={cardPicture(image)} alt="" loading="lazy" decoding="async" />
        </button>
      ))}
    </div>
  );
}
