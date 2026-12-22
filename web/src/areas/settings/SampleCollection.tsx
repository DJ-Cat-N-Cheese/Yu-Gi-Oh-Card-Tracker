import { useState } from "react";

import { fileNow } from "../../data/renames";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { isSample } from "../../data/whichOpen";
import { Button } from "../../ui/Button";
import { DeleteCollection } from "../../ui/DeleteCollection";
import { List, Row } from "../../ui/Row";
import { SampleButton } from "../../ui/SampleButton";

/** Make a sample collection, and delete the ones that are there. Deleting asks first and can be undone. */
export function SampleCollection() {
  const { files } = useOpenCollection();
  const [leaving, setLeaving] = useState<string>();
  const samples = files?.filter(isSample) ?? [];
  return (
    <section aria-labelledby="settings-sample">
      <h3 id="settings-sample">Sample collection</h3>
      <p className="small">About 100 random cards to try things out. Your own collections stay as they are.</p>
      {samples.length > 0 && (
        <List label="Sample collections">
          {samples.map((file) => (
            <Row key={file} title={collectionName(file)} actions={<Button small onClick={() => setLeaving(file)}>Delete<span className="sr"> {collectionName(file)}</span></Button>} />
          ))}
        </List>
      )}
      <SampleButton />
      {leaving !== undefined && <DeleteCollection file={fileNow(leaving)} was={leaving} onClose={() => setLeaving(undefined)} />}
    </section>
  );
}
