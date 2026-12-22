import "../styles/tokens.css";
import "../styles/base.css";
import "../styles/components.css";
import "../styles/shell.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { watchConnection } from "../api/connection";
import { queryClient } from "../data/queryClient";
import { App } from "./App";
import { newAddress } from "./oldAddresses";

const { pathname, search, hash } = window.location;
const moved = newAddress(pathname + search + hash);
if (moved) window.history.replaceState(null, "", moved);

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
