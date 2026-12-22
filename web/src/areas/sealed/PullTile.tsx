import { cardAddress, cardPicture } from "../../data/addresses";
import { useOpenLibrary } from "../../data/openLibrary";
import { imageOf, type Pull } from "../../data/openings";
import { CardTile } from "../../ui/CardTile";
import { cardOf, codeOf, dayPrice, pullName, rarityNameOf } from "./words";

/** A pulled card with what it was worth on the opening day. */
export function PullTile({ pull }: { pull: Pull }) {
  const { library } = useOpenLibrary();
  const image = imageOf(pull);
  const code = codeOf(pull);
  const rarity = rarityNameOf(pull);
  const card = cardOf(pull);
  return (
    <CardTile
      name={pullName(pull)} picture={image === null ? undefined : cardPicture(image)} rarity={library?.rarities.find(({ label }) => label.toLowerCase() === rarity.toLowerCase())} code={code}
      to={card === null ? "/sealed" : cardAddress(card, { code, rarity, image: image ?? undefined })} price={dayPrice(pull)}
    />
  );
}
