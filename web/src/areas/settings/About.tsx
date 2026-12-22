import { useQuery } from "@tanstack/react-query";

import { List, Row } from "../../ui/Row";
import { settingsQuery } from "./data";
import { GUIDES } from "./links";

const link = (address: string, text: string) => <a href={address} target="_blank" rel="noreferrer">{text}</a>;

export function About() {
  const version = useQuery(settingsQuery).data?.version;
  return (
    <>
      <List label="About">
        {version && <Row title="Version" figure={version} />}
        <Row title="Documentation" figure={link(GUIDES.docs, "Open")} />
        <Row title="Source code" figure={link(GUIDES.github, "GitHub")} />
        <Row title="Report a problem" figure={link(GUIDES.problem, "GitHub")} />
        <Row title="License" figure={<>{link(GUIDES.license, "MIT")}, {link(GUIDES.parts, "other parts")}</>} />
        <Row title="Qwen3-VL 2B" detail="Second look at hard cards, only if you download it. Apache License 2.0" figure={link("https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF", "Hugging Face")} />
        <Row title="llama.cpp" detail="Runs the second look, downloaded with it. MIT License" figure={link("https://github.com/ggml-org/llama.cpp", "GitHub")} />
        <Row title="Card pictures" detail="YGOPRODeck, YGOResources, Yugipedia" />
      </List>
      <p className="small">A fan project, not made or approved by Konami. Names and card pictures belong to their owners.</p>
    </>
  );
}
