import { useLayoutEffect } from "react";

// iOS Home Screen apps can give fixed inset:0 a shorter containing block than
// the visible viewport. Size the normal-flow shell explicitly, also on resume
// and when the keyboard opens. Do not reflow the desk during pinch zoom.
export function usePhoneViewport(phone: boolean): void {
  useLayoutEffect(() => {
    if (!phone) return;
    const root = document.documentElement;
    const viewport = window.visualViewport;
    const update = () => {
      if (viewport && Math.abs(viewport.scale - 1) > 0.01) return;
      const height = viewport?.height ?? window.innerHeight;
      if (height > 0) root.style.setProperty("--desk-height", `${height}px`);
    };
    root.classList.add("phone-viewport");
    update();
    window.addEventListener("resize", update);
    window.addEventListener("pageshow", update);
    document.addEventListener("visibilitychange", update);
    viewport?.addEventListener("resize", update);
    return () => {
      root.classList.remove("phone-viewport");
      root.style.removeProperty("--desk-height");
      window.removeEventListener("resize", update);
      window.removeEventListener("pageshow", update);
      document.removeEventListener("visibilitychange", update);
      viewport?.removeEventListener("resize", update);
    };
  }, [phone]);
}
