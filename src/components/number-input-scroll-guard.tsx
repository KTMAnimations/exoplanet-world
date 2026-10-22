"use client";

import { useEffect } from "react";

export function NumberInputScrollGuard() {
  useEffect(() => {
    const keepNumber = (event: WheelEvent) => {
      const input = event.target;
      if (input instanceof HTMLInputElement && input.type === "number" && document.activeElement === input) {
        // Remove native wheel stepping without consuming the page's scroll.
        input.blur();
      }
    };
    document.addEventListener("wheel", keepNumber, { capture: true, passive: true });
    return () => document.removeEventListener("wheel", keepNumber, { capture: true });
  }, []);
  return null;
}
