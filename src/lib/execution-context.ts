"use client";
import { createContext, useContext, useEffect } from "react";
//browser workspace supplies review control mode
export const ExecutionContext = createContext<"server" | "browser">("server");
export const ObservationLoadingContext = createContext("");

//only observation controls use this transport
//local snapshots wake readers early
export type ObservationResponse = Response & {
  whenUpdated?: (lifetime: AbortSignal, refresh: () => void, fallbackMs?: number) => void;
};
type ObservationFetch = (...args: Parameters<typeof fetch>) => Promise<ObservationResponse>;
export const ObservationFetchContext = createContext<ObservationFetch | null>(null);
export const ObservationArtifactContext = createContext<((jobId: string, path: string) => string | undefined) | null>(null);
const networkFetch: typeof fetch = (input, init) => globalThis.fetch(input, init);
export function useObservationFetch(): ObservationFetch {
  return useContext(ObservationFetchContext) ?? networkFetch;
}


export const ObservationActivityContext = createContext<(active: boolean) => void>(() => {});
export function useObservationActivity(active: boolean) {
  const report = useContext(ObservationActivityContext);
  useEffect(() => { report(active); return () => report(false); }, [report, active]);
}
