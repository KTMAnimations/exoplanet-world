export const ACCOUNT_NAME_LIMIT = 80;

/** A person's name as typed, with spacing tidied; null when it cannot be saved. */
export function normalizeAccountName(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const name = value.normalize("NFC").replace(/\s+/g, " ").trim();
  if (!name || [...name].length > ACCOUNT_NAME_LIMIT || /[\p{Cc}\p{Cf}]/u.test(name)) return null;
  return name;
}
