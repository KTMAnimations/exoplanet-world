"use client";
import { createContext, useContext, useEffect } from "react";
/** The standalone browser workspace supplies this to shared review controls. */
export const ExecutionContext = createContext<"server" | "browser">("server");
export const ObservationLoadingContext = createContext("");

// Only the observation controls use this transport. Account requests, server
// polling and other observations must continue to use the real network.
/** Local snapshots can wake a reader as soon as newer data exists. */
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
