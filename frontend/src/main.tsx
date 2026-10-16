import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Desk } from "./desk/Desk";
import "./styles.css";
import "./noscroll.css";
import "./workspace.css";

// A home-screen app owns the whole screen, but iOS can hand the page a window that stops
// short of the bottom edge, leaving a dead band under the tab bar. Size the desk to the screen.
function fitHomeScreenApp() {
  if (!(navigator as Navigator & { standalone?: boolean }).standalone) return;
  const portrait = window.matchMedia("(orientation: portrait)").matches;
  const long = Math.max(screen.width, screen.height);
  const short = Math.min(screen.width, screen.height);
  const full = portrait ? long : short;
  document.documentElement.style.setProperty("--app-h", `${Math.max(window.innerHeight, full)}px`);
}
fitHomeScreenApp();
window.addEventListener("resize", fitHomeScreenApp);
window.addEventListener("orientationchange", () => window.setTimeout(fitHomeScreenApp, 250));

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Desk popout={new URLSearchParams(window.location.search).get("popout") ?? undefined} />
  </StrictMode>,
);
