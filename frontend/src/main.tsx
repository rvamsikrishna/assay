import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { readToken, setToken } from "./api";
import { App } from "./App";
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
