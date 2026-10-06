export type Pixel = [number, number];

export type ObservationSettings = {
  planet_name: string;
  pixel_binning: string;
  filter_name: string;
  latitude: number | null;
  longitude: number | null;
  elevation: number | null;
  filter_min_nm: number | null;
  filter_max_nm: number | null;
};

export type ReductionSelection = ObservationSettings & {
  reference_frame: string;
  target: Pixel;
  comparisons: Pixel[];
  excluded_frames: string[];
};

export type ObservationReview = {
  excluded_frames?: string[];
  revision: string;
  frames: {
    path: string;
    name: string;
    width: number;
    height: number;
    observed_at: string | null;
    error: string | null;
    warning?: string | null;
  }[];
  settings: ObservationSettings;
  settings_sources?: Partial<Record<keyof ObservationSettings, { kind: "header" | "assumed" | "missing"; detail: string; url?: string }>>;
  telescope: string;
  calibrations: { darks: boolean; flats: boolean; biases: boolean };
  calibration_review?: { counts: { darks: number; flats: number; biases: number }; skipped: { file: string; kind: string; reason: string }[] };
  filters: string[];
};
