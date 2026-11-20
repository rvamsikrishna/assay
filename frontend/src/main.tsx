import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { readToken, setToken } from "./api";
import { App } from "./App";
// Fonts are bundled, not fetched (both OFL 1.1); only the weights the stylesheet uses.
import "@fontsource/ibm-plex-sans/400.css";
import "@fontsource/ibm-plex-sans/500.css";
import "@fontsource/ibm-plex-sans/600.css";
import "@fontsource/jetbrains-mono/400.css";
import "@fontsource/jetbrains-mono/600.css";
import "./styles.css";

setToken(readToken());

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}
