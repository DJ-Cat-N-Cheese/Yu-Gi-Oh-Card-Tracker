import { useNavigate } from "react-router";

import { api, take } from "../api/client";
import { useChange } from "../data/change";
import { BEFORE_SAMPLE, collectionName, isSample, useOpenCollection } from "../data/openCollection";
import { useRememberChoice } from "../data/preferences";
import { Button } from "./Button";
import { NotSavedNote } from "./NotSavedNote";
import { say } from "./say";

/** Makes a collection of random cards to try things out. It opens when it is there. */
export function SampleButton() {
  const { file, choose } = useOpenCollection();
  const remember = useRememberChoice();
  const navigate = useNavigate();
  const create = useChange({
    send: (_: null, once) => take(api.POST("/api/v1/collections/sample", { headers: once })),
    refreshes: ["collections"],
    onSaved: (made) => {
      if (!made) return;
      if (file && !isSample(file)) remember({ choices: { [BEFORE_SAMPLE]: file } });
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
