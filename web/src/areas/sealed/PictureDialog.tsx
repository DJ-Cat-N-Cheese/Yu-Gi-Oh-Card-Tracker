import { useState } from "react";

import { api, take } from "../../api/client";
import { onceKnown, useHeld, useLedgerChange } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { FileDrop } from "../../ui/FileDrop";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { ownPictureOf, useFresh } from "./data";
import type { Product } from "./words";

/** `null`: the own picture goes. */
interface Wanted { id: string; name: string; photo: File | null }

/** An own picture instead of that of the set. On a phone the same field offers the camera. */
export function PictureDialog({ open, product: asked, onClose }: { open: boolean; product: Product | undefined; onClose: () => void }) {
  const [photo, setPhoto] = useState<File>();
  const save = useLedgerChange(
    ({ id, photo: file }: Wanted, key) => {
      const path = { product_id: id };
      if (!file) return take(api.DELETE("/api/v1/sealed/products/{product_id}/image", { params: { path }, headers: key }));
      const body = new FormData();
      body.set("file", file);
      return take(api.POST("/api/v1/sealed/products/{product_id}/image", { params: { path }, body: body as never, headers: key }));
    },
    ({ name, photo: file }) => (file ? `${name} has a new picture` : `Removed the picture of ${name}`), () => onClose(),
  );
  const isLocked = save.problem?.saved === "unknown";
  const product = useHeld(asked, save)?.product;
  useFresh(open, () => { if (!isLocked) setPhoto(undefined); });
  const own = product && ownPictureOf(product);
  const run = (file: File | null) => { if (product) onceKnown(save)({ id: product.id, name: product.name, photo: file }); };
  return (
    <Dialog
      open={open} onClose={onClose} title={`Picture of ${product?.name ?? "it"}`}
      actions={
        <>
          <Button onClick={onClose}>Cancel</Button>
          {own && !photo && <Button look="danger" busy={save.busy} onClick={() => run(null)}>Remove picture</Button>}
          {photo && <Button look="main" busy={save.busy} onClick={() => run(photo)}>Save</Button>}
        </>
      }
    >
      <NotSavedNote change={save} />
      {photo ? <Chosen key={`${photo.name}${photo.lastModified}`} file={photo} /> : own && <img className="sealed-photo" src={own} alt="The present one" />}
      {!isLocked && <FileDrop label={photo || own ? "Choose another picture" : "Choose a picture or drop it here"} hint="JPEG, PNG, WebP or GIF, at most 10 MB. Without one the picture of the set is shown." accept=".jpg,.jpeg,.png,.webp,.gif" onFiles={([first]) => first && setPhoto(first)} />}
    </Dialog>
  );
}

function Chosen({ file }: { file: File }) {
  const [address] = useState(() => URL.createObjectURL(file));
  return <img className="sealed-photo" src={address} alt="The new one" />;
}
