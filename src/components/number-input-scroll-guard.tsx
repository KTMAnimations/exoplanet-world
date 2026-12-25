"use client";

import { useEffect } from "react";

export function NumberInputScrollGuard() {
  useEffect(() => {
    const keepNumber = (event: WheelEvent) => {
      const input = event.target;
      if (input instanceof HTMLInputElement && input.type === "number" && document.activeElement === input) {
        //stop wheel stepping without blocking scroll
        input.blur();
      }
    };
    document.addEventListener("wheel", keepNumber, { capture: true, passive: true });
    return () => document.removeEventListener("wheel", keepNumber, { capture: true });
  }, []);
  return null;
}
