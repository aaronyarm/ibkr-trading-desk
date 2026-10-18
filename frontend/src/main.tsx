import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Desk } from "./desk/Desk";
import "./styles.css";
import "./noscroll.css";
import "./workspace.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <div className="ios-status-surface" aria-hidden="true" />
    <Desk popout={new URLSearchParams(window.location.search).get("popout") ?? undefined} />
  </StrictMode>,
);
