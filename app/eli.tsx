"use client";
import { useLayoutEffect, useSyncExternalStore } from "react";

/** ELI10 mode: a flag on <html data-eli="1">. CSS shows the .eli notes; this button flips it. */
const subscribe = (cb: () => void) => {
  window.addEventListener("eli", cb);
  return () => window.removeEventListener("eli", cb);
};
const read = () => document.documentElement.dataset.eli === "1";

export function EliToggle() {
  const on = useSyncExternalStore(subscribe, read, () => false);
  useLayoutEffect(() => {
    try {
      if (localStorage.getItem("eli") === "1") document.documentElement.dataset.eli = "1";
      else delete document.documentElement.dataset.eli;
      window.dispatchEvent(new Event("eli"));
    } catch {}
  }, []);
  const flip = () => {
    const v = !on;
    document.documentElement.dataset.eli = v ? "1" : "0";
    try {
      localStorage.setItem("eli", v ? "1" : "0");
    } catch {}
    window.dispatchEvent(new Event("eli"));
  };
  return (
    <button
      type="button"
      className="eli-btn"
      aria-pressed={on}
      onClick={flip}
      title="Explain like I'm 10: adds plain-English notes to every chart and number"
    >
      <span className="eli-dot" aria-hidden="true" />
      {on ? "ELI10 on" : "Explain like I'm 10"}
    </button>
  );
}