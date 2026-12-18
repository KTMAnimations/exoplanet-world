export const ACCOUNT_NAME_LIMIT = 80;

/**
 * A person's name as typed, with spacing tidied; null when it cannot be saved. A name typed without any
 * capital letter gets one at the start of each part ("agent meow" becomes "Agent Meow"). A name typed
 * with capitals keeps them as they are, so "Ludwig van Beethoven" and "McDonald" are not altered.
 */
export function normalizeAccountName(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const name = value.normalize("NFC").replace(/\s+/g, " ").trim();
  if (!name || [...name].length > ACCOUNT_NAME_LIMIT || /[\p{Cc}\p{Cf}]/u.test(name)) return null;
  if (/\p{Lu}|\p{Lt}/u.test(name)) return name;
  return name.replace(/(^|[\s\-'’])(\p{Ll})/gu, (_match, before: string, letter: string) => before + letter.toUpperCase());
}
