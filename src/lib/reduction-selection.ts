export type Pixel = [number, number];

export type RefitSelection = { revision: string; latitude: number; longitude: number; elevation: number;
  telescope: string; observatory: string; width: number; height: number; exposure: number; omega: number; stellar: Record<string, number> };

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
  green_channel_confirmed?: boolean;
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
    bayer_pattern?: string;
    screening?: { background_adu?: number; background_noise_adu?: number; background_group_count: number; background_deviation: number | null; sequence_warning: string | null; unavailable?: string };
  }[];
  settings: ObservationSettings;
  settings_sources?: Partial<Record<keyof ObservationSettings, { kind: "header" | "assumed" | "missing"; detail: string; url?: string }>>;
  telescope: string;
  calibrations: { darks: boolean; flats: boolean; biases: boolean };
  calibration_review?: { counts: { darks: number; flats: number; biases: number }; skipped: { file: string; kind: string; reason: string }[] };
  filters: string[];
};
