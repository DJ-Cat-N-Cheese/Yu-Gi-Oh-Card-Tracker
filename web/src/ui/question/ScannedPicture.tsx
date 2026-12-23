import { useFailedPictures } from "../failedPicture";
import { Icon } from "../Icon";
import type { IconShape } from "../icons";
import { PictureButton } from "../PictureWindow";

interface ScannedPictureProps {
  address: string | null | undefined;
  name: string;
  alt: string;
  onOpen: () => void;
  icon?: IconShape;
  /** Class of the sign for "no picture". */
  none?: string;
}

/** A picture of a scan, or the sign for none: also if it is gone, as those of the older scanner are. */
export function ScannedPicture({ address, name, alt, onOpen, icon = "camera", none = "review-none" }: ScannedPictureProps) {
  const [failed, fail] = useFailedPictures();
  if (!address || failed.has(address)) return <span className={none}><Icon name={icon} /></span>;
  return <PictureButton name={name} onOpen={onOpen}><img src={address} alt={alt} onError={() => fail(address)} /></PictureButton>;
}
