"use client";
import { useEffect, useState } from "react";
import { readApiResponse } from "@/lib/api-response";

export function AstrometryAccountSettings({ accountId }: { accountId: string }) {
  const [key, setKey] = useState("");
  const [configured, setConfigured] = useState(false);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/account/astrometry", { cache: "no-store", signal: controller.signal })
      .then(response => readApiResponse<{ configured: boolean }>(response, "Could not load API key settings"))
      .then(result => { if (!controller.signal.aborted) { setConfigured(result.configured); setLoading(false); } })
      .catch(error => { if (!controller.signal.aborted) { setMessage(error instanceof Error ? error.message : "Could not load settings."); setLoading(false); } });
    return () => controller.abort();
  }, [accountId]);
  const save = async (method: "PUT" | "DELETE") => {
    setLoading(true); setMessage("");
    try {
      const response = await fetch("/api/account/astrometry", { method, headers: { "Content-Type": "application/json" },
        ...(method === "PUT" ? { body: JSON.stringify({ api_key: key.trim() }) } : {}) });
      const result = await readApiResponse<{ configured: boolean }>(response, "Could not save API key");
      setConfigured(result.configured); setKey(""); setMessage(method === "PUT" ? "API key saved to your account." : "API key removed.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Could not save API key."); }
    finally { setLoading(false); }
  };
  return <section className="review-settings"><h2>Astrometry.net</h2><p className="review-help">Save your API key to your AAVSO-linked account. It will be used automatically when you plate solve any observation. Without a personal key, the site’s shared key is used when available.</p>
    <p>{configured ? "Your API key is saved." : "No personal API key saved."} <a href="https://nova.astrometry.net/api_help" target="_blank" rel="noreferrer">Find your Astrometry.net key</a></p>
    <form onSubmit={event => { event.preventDefault(); void save("PUT"); }}><label>Astrometry.net API key <input type="password" autoComplete="off" value={key} onChange={event => setKey(event.target.value)} disabled={loading} placeholder={configured ? "Enter a replacement key" : "Enter your API key"} /></label> <button className="secondary-button" disabled={loading || !key.trim()}>{configured ? "Replace key" : "Save key"}</button> {configured && <button type="button" className="secondary-button" disabled={loading} onClick={() => void save("DELETE")}>Remove key</button>}</form>
    {message && <p role="status" className="field-note">{message}</p>}
  </section>;
}
