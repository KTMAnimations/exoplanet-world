/** Public archives that observations are imported from.
 *
 * Imports are named `<prefix><target>-<night>.zip`. LCO, Liverpool, ESO and NOIRLab imports keep their original
 * FITS in a directory of role folders (`science/`, plus `bias/`, `darks/` and `flats/` for raw archives); a
 * browser run receives each file at its dataset-relative path. services/worker/app/archive_providers.py holds the
 * same directory rules for the worker, and scripts/test-browser-import-prefetch.mjs checks that the two agree. */
export type ArchiveProvider = "microobservatory" | "lco" | "liverpool" | "eso" | "noirlab";
export type DirectoryProvider = Exclude<ArchiveProvider, "microobservatory">;
export type ArchiveRole = "science" | "bias" | "dark" | "flat";

export const ARCHIVE_PROVIDERS: readonly ArchiveProvider[] = ["microobservatory", "lco", "liverpool", "eso", "noirlab"];

/** The start of an import's job source name. */
export const ARCHIVE_SOURCE_PREFIX: Record<ArchiveProvider, string> = {
  microobservatory: "MicroObservatory-", lco: "LCO-", liverpool: "Liverpool-", eso: "ESO-", noirlab: "NOIRLab-",
};
/** Any archive import's source name. */
export const ARCHIVE_SOURCE = /^(MicroObservatory|LCO|Liverpool|ESO|NOIRLab)-/;

export const ARCHIVE_NAME: Record<ArchiveProvider, string> = {
  microobservatory: "MicroObservatory", lco: "Las Cumbres Observatory", liverpool: "Liverpool Telescope",
  eso: "ESO SPECULOOS-South", noirlab: "NOIRLab",
};

export const ROLE_FOLDERS: Record<ArchiveRole, string> = { science: "science", bias: "bias", dark: "darks", flat: "flats" };

const ALL_ROLES: readonly ArchiveRole[] = ["science", "bias", "dark", "flat"];
/** Directory transport: descriptor kind, original filenames, the roles a directory may hold, and whether its
 *  science frames are already pipeline-calibrated. */
export const ARCHIVE_DIRECTORIES = {
  lco: { kind: "lco-directory", name: /^[A-Za-z0-9-]+-e91\.fits\.fz$/i, roles: ["science"], calibrated: true },
  liverpool: { kind: "liverpool-directory", name: /^[qh]_e_\d{8}_\d+_\d+_\d+_1\.fits(?:\.gz)?$/, roles: ["science"], calibrated: true },
  eso: { kind: "eso-directory", name: /^SPECU[1-4]\.\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.\d{3}\.fits\.fz$/, roles: ALL_ROLES, calibrated: false },
  noirlab: { kind: "noirlab-directory", name: /^noirlab-[a-f0-9]{32}\.fits\.fz$/, roles: ALL_ROLES, calibrated: false },
} as const satisfies Record<DirectoryProvider, { kind: string; name: RegExp; roles: readonly ArchiveRole[]; calibrated: boolean }>;
export type DirectoryKind = (typeof ARCHIVE_DIRECTORIES)[DirectoryProvider]["kind"];
export const DIRECTORY_KINDS = Object.values(ARCHIVE_DIRECTORIES).map(item => item.kind) as DirectoryKind[];

export function isArchiveSource(sourceName: string | null | undefined): boolean {
  return ARCHIVE_SOURCE.test(sourceName ?? "");
}

export function archiveProviderOf(sourceName: string | null | undefined): ArchiveProvider | null {
  return ARCHIVE_PROVIDERS.find(provider => (sourceName ?? "").startsWith(ARCHIVE_SOURCE_PREFIX[provider])) ?? null;
}

export function isDirectoryProvider(value: unknown): value is DirectoryProvider {
  return typeof value === "string" && Object.hasOwn(ARCHIVE_DIRECTORIES, value);
}

export function directoryProvider(kind: unknown): DirectoryProvider | null {
  return (Object.keys(ARCHIVE_DIRECTORIES) as DirectoryProvider[]).find(provider => ARCHIVE_DIRECTORIES[provider].kind === kind) ?? null;
}

/** A frame's dataset-relative path is `<role folder>/<original filename>`. */
export function archiveFramePath(provider: DirectoryProvider, path: string): boolean {
  const spec = ARCHIVE_DIRECTORIES[provider], parts = path.split("/");
  return parts.length === 2 && spec.roles.some(role => ROLE_FOLDERS[role] === parts[0]) && spec.name.test(parts[1]);
}

/** The folder a frame is mounted in. */
export const archiveFrameFolder = (path: string) => path.slice(0, path.lastIndexOf("/"));
/** The original filename a saved copy of a frame records; science frames saved before calibration folders existed
 *  recorded the same name. */
export const archiveFrameName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
