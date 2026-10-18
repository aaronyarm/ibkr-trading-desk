import { useLayoutEffect } from "react";

// Home Screen iOS can under-report BOTH innerHeight and visualViewport.height
// by the status-bar inset on launch. Use the large CSS viewport in standalone
// mode; only use the visual viewport there when an input keyboard reduces it.
export function usePhoneViewport(phone: boolean): void {
  useLayoutEffect(() => {
    if (!phone) return;
    const root = document.documentElement;
    const viewport = window.visualViewport;
    const standalone = (navigator as Navigator & { standalone?: boolean }).standalone === true
      || window.matchMedia("(display-mode: standalone)").matches;
    const update = () => {
      if (viewport && Math.abs(viewport.scale - 1) > 0.01) return;
      const editing = document.activeElement?.matches("input, textarea, [contenteditable='true']");
      const keyboard = editing && viewport && window.innerHeight - viewport.height > 150;
      if (standalone && !keyboard) {
        root.style.setProperty("--desk-height", "100lvh");
        return;
      }
      const height = viewport?.height ?? window.innerHeight;
      if (height > 0) root.style.setProperty("--desk-height", `${height}px`);
    };
    root.classList.add("phone-viewport");
    if (standalone) root.classList.add("phone-standalone");
    update();
    window.addEventListener("resize", update);
    window.addEventListener("pageshow", update);
    document.addEventListener("visibilitychange", update);
    document.addEventListener("focusin", update);
    document.addEventListener("focusout", update);
    viewport?.addEventListener("resize", update);
    return () => {
      root.classList.remove("phone-viewport");
      root.classList.remove("phone-standalone");
      root.style.removeProperty("--desk-height");
      window.removeEventListener("resize", update);
      window.removeEventListener("pageshow", update);
      document.removeEventListener("visibilitychange", update);
      document.removeEventListener("focusin", update);
      document.removeEventListener("focusout", update);
      viewport?.removeEventListener("resize", update);
    };
  }, [phone]);
}
