import "../styles/tokens.css";
import "../styles/base.css";
import "../styles/components.css";
import "../styles/shell.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { watchConnection } from "../api/connection";
import { onDataReplaced } from "../api/dataName";
import { queryClient } from "../data/queryClient";
import { reloadReplaced } from "../ui/reloadPage";
import { App } from "./App";
import { PERHAPS_OLD } from "./nav";

async function start(): Promise<void> {
  const { pathname, search, hash } = window.location;
  if (PERHAPS_OLD.test(pathname + search)) {
    const { newAddress } = await import("./oldAddresses");
    const moved = newAddress(pathname + search + hash);
    if (moved) window.history.replaceState(null, "", moved);
  }
  onDataReplaced(reloadReplaced);
  watchConnection();
  const root = document.getElementById("root");
  if (!root) throw new Error("index.html has no #root");
  createRoot(root).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <App />
      </QueryClientProvider>
    </StrictMode>,
  );
}

void start();
