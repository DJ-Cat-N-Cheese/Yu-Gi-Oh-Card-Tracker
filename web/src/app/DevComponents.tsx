import { useState } from "react";

import { Button, ButtonLink, IconButton } from "../ui/Button";
import { CheckBox, PasswordField, Select, Switch, TextField } from "../ui/Field";
import { Loading } from "../ui/Loading";
import { Note } from "../ui/Note";
import { Empty, Page } from "../ui/Page";

const LONG_NAME = "Magicians' Souls of the Forgotten Sky Temple Archfiend-Synchro-Fusion-Pendulum-Dragon Summoned by the Unbreakable Spirit";

/** Every part of src/ui once, for builders and for the browser tests. Not in the release build. */
export function Component() {
  const [on, setOn] = useState(true);
  return (
    <Page title="Components" intro="Everything in src/ui." actions={<Button look="main">Main action</Button>}>
      <Section title="Buttons">
        <Button>Normal</Button>
        <Button look="main">Main</Button>
        <Button look="quiet">Quiet</Button>
        <Button look="danger">Delete</Button>
        <Button look="confirm">Delete now</Button>
        <Button small>Small</Button>
        <Button disabled>Disabled</Button>
        <Button busy>Saving</Button>
        <ButtonLink to="/">Link</ButtonLink>
        <IconButton icon="more" label="More actions" />
      </Section>
      <Section title="Fields">
        <TextField label="Name" hint="As printed on the card" defaultValue="Blue-Eyes White Dragon" />
        <TextField label="Pages" error="Enter a number from 1 to 100." defaultValue="0" inputMode="numeric" />
        <PasswordField label="New password" autoComplete="new-password" />
        <Select label="Condition" defaultValue="Near Mint">
          <option>Mint</option>
          <option>Near Mint</option>
          <option>Played</option>
        </Select>
        <CheckBox label="First edition" defaultChecked />
        <CheckBox label="Not available" disabled />
        <Switch label="Update prices every day" checked={on} onChange={(event) => setOn(event.target.checked)} />
      </Section>
      <Section title="Notes">
        <Note>Plain information.</Note>
        <Note kind="good">Everything was saved.</Note>
        <Note kind="warn" action={<Button small>Try again</Button>}>
          One source did not answer.
        </Note>
        <Note kind="bad">The file could not be read.</Note>
      </Section>
      <Section title="Loading and empty">
        <Loading lines={3} />
        <Empty title="No cards yet" action={<Button look="main">Add cards</Button>}>
          Scan them, import a list or add them by hand.
        </Empty>
      </Section>
      <Section title={`Long names: ${LONG_NAME}`}>
        <TextField label={LONG_NAME} hint={LONG_NAME} error={LONG_NAME} defaultValue={LONG_NAME} />
        <Select label="Card" defaultValue={LONG_NAME}>
          <option>{LONG_NAME}</option>
        </Select>
        <CheckBox label={LONG_NAME} />
        <Switch label={LONG_NAME} defaultChecked />
        <Note kind="warn" action={<Button small>{LONG_NAME}</Button>}>
          {LONG_NAME}
        </Note>
        <Button>{LONG_NAME}</Button>
      </Section>
    </Page>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="dev-section">
      <h2>{title}</h2>
      {children}
    </section>
  );
}
