import { useNavigate } from "react-router";

import { api, take } from "../api/client";
import { useChange } from "../data/change";
import { collectionName, useOpenCollection } from "../data/openCollection";
import { Button } from "./Button";
import { NotSavedNote } from "./NotSavedNote";
import { say } from "./say";

/** Makes a collection of random cards to try things out. It opens when it is there. */
export function SampleButton() {
  const { choose } = useOpenCollection();
  const navigate = useNavigate();
  const create = useChange({
    send: (_: null, once) => take(api.POST("/api/v1/collections/sample", { headers: once })),
    refreshes: ["collections"],
    onSaved: (made) => {
      if (!made) return;
      choose(made.file);
      say(`${collectionName(made.file)} created`);
      void navigate("/cards");
    },
  });
  return (
    <>
      <Button busy={create.busy} onClick={() => create.run(null)}>Try it with sample cards</Button>
      <NotSavedNote change={create} />
    </>
  );
}
