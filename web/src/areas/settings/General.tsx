import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { manifestQuery } from "../../data/catalog";
import { useChange } from "../../data/change";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { Button, ButtonLink } from "../../ui/Button";
import { Select, Switch } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { withoutNotSaved } from "../../data/tries";
import { say } from "../../ui/say";
import { settingsQuery } from "./data";

const LANGUAGES = ["en", "de", "fr", "it", "pt"] as const;
type Language = (typeof LANGUAGES)[number];
const languageName = new Intl.DisplayNames("en", { type: "language" });

/** Each one takes effect at once, and is its own way back. */
export function General() {
  const preferences = usePreferences();
  const remember = useRememberChoice();
  return (
    <>
      <CardLanguage />
      <Switch label={<>Cardmadillo<br /><small>Walks by now and then</small></>} checked={preferences?.guest !== false} disabled={!preferences} onChange={({ target }) => remember({ guest: target.checked })} />
      <div><ButtonLink to="/scan/lab"><Icon name="camera" />Scan lab</ButtonLink></div>
    </>
  );
}

function CardLanguage() {
  const client = useQueryClient();
  const { data, error, refetch } = useQuery(settingsQuery);
  const here = useQuery(manifestQuery).data?.catalog.languages;
  const [asked, setAsked] = useState<Language>();
  const change = useChange({
    send: (body: { language: Language }, once) => take(api.PATCH("/api/v1/settings/app", { body, headers: once, keepalive: true })), // also if the page is left right after it
    refreshes: ["settings"],
    apply: (cache, saved) => cache.setQueryData(settingsQuery.queryKey, saved),
    onSaved: () => setAsked(undefined),
    onNotSaved: () => setAsked(undefined),
  });
  const download = useChange({
    send: (body: { language: string }, once) => take(api.POST("/api/v1/db/refresh", { body, headers: once })),
    refreshes: ["app", "updates"],
    onSaved: (saved) => {
      const left = saved?.unreleased_skipped ? `. Not released yet, left out: ${counted(saved.unreleased_skipped, "printing")}` : "";
      say(saved ? `${languageName.of(saved.language)}: ${counted(saved.cards, "card")}${left}` : "Downloaded");
      void client.invalidateQueries({ queryKey: manifestQuery.queryKey });
    },
  });
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : <Loading lines={1} label="Loading the settings" />;
  const language = asked ?? data.app.language;
  const isMissing = here !== undefined && !here.includes(language);
  return (
    <>
      <Select
        label="Language of card texts"
        value={language}
        disabled={change.busy}
        onChange={({ target }) => {
          setAsked(target.value as Language);
          change.run({ language: target.value as Language });
        }}
      >
        {LANGUAGES.map((one) => <option key={one} value={one}>{languageName.of(one)}</option>)}
      </Select>
      <NotSavedNote change={change} />
      {isMissing && (
        <Note action={<Button small busy={download.busy} onClick={() => download.run({ language })}><Icon name="download" />Download</Button>}>
          {languageName.of(language)} texts are not here yet.
        </Note>
      )}
      {/* A download saves nothing of yours. */}
      <NotSavedNote change={{ ...download, problem: download.problem && { ...download.problem, text: withoutNotSaved(download.problem.text) } }} />
    </>
  );
}
