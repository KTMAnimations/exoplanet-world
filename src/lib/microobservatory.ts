export type ArchiveRun = {
  id: string;
  target: string;
  night: string;
  telescope: string;
  site: string;
  camera: string;
  exposure: number;
  filter: string;
  start: string;
  end: string;
  frames: number;
  darks: number;
};

export type ArchiveListing = { runs: ArchiveRun[]; fetched_at: string; source_url: string };
