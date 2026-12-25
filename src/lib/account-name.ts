export const ACCOUNT_NAME_LIMIT = 80;

//tidy name, capitalize only if all lowercase
export function normalizeAccountName(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const name = value.normalize("NFC").replace(/\s+/g, " ").trim();
  if (!name || [...name].length > ACCOUNT_NAME_LIMIT || /[\p{Cc}\p{Cf}]/u.test(name)) return null;
  if (/\p{Lu}|\p{Lt}/u.test(name)) return name;
  return name.replace(/(^|[\s\-'’])(\p{Ll})/gu, (_match, before: string, letter: string) => before + letter.toUpperCase());
}
