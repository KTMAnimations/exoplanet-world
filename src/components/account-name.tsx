"use client";
import { useState } from "react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { ACCOUNT_NAME_LIMIT, accountDisplayName, normalizeAccountName } from "@/lib/account-name";

export function AccountNameForm({ name, onSaved, autoFocus = false, children }: {
  name: string | null; onSaved: (name: string) => void; autoFocus?: boolean; children?: React.ReactNode;
}) {
  const [value, setValue] = useState(name ?? "");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const typed = normalizeAccountName(value);
  const preview = accountDisplayName(value);
  const save = async () => {
    setSaving(true); setMessage("");
    try {
      const response = await fetch("/api/account/name", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: value }) });
      const result = await readApiResponse<{ name: string }>(response, "Could not save your name");
      setValue(result.name); setMessage("Name saved.");
      onSaved(result.name);
    } catch (error) { setMessage(apiErrorMessage(error, "Could not save your name")); }
    finally { setSaving(false); }
  };
  return <>
    <form className="settings-key-form" onSubmit={event => { event.preventDefault(); void save(); }}>
      <label>Name<input type="text" autoComplete="name" maxLength={ACCOUNT_NAME_LIMIT} autoFocus={autoFocus} value={value} onChange={event => setValue(event.target.value)} disabled={saving} /></label>
      <p className="field-note">{preview ? `Shown as ${preview}` : "First and middle names become initials, e.g. A B Smith"}</p>
      <div className="settings-account-actions">
        <button className="secondary-button" disabled={saving || !typed || typed === name}>Save name</button>
        {children}
      </div>
    </form>
    {message && <p role="status" className="field-note">{message}</p>}
  </>;
}
