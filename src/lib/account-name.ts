export const ACCOUNT_NAME_LIMIT = 80;

/** A person's name as typed, with spacing tidied; null when it cannot be saved. */
export function normalizeAccountName(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const name = value.normalize("NFC").replace(/\s+/g, " ").trim();
  if (!name || [...name].length > ACCOUNT_NAME_LIMIT || /[\p{Cc}\p{Cf}]/u.test(name)) return null;
  return name;
}

/**
 * AAVSO-style short form: every given name becomes a single initial and the
 * surname is kept whole — "Alex Blake Smith" -> "A B Smith". A single word is returned
 * unchanged. Returns null for anything normalizeAccountName rejects.
 */
export function accountDisplayName(value: unknown): string | null {
  const name = normalizeAccountName(value);
  if (!name) return null;
  const parts = name.split(" ");
  if (parts.length < 2) return name;
  const surname = parts[parts.length - 1];
  const initials = parts.slice(0, -1).map(part => [...part][0].toUpperCase());
  return [...initials, surname].join(" ");
}
