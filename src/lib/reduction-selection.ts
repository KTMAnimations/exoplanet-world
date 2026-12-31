export type Pixel = [number, number];

export type RefitSelection = { revision: string; latitude: number; longitude: number; elevation: number;
  telescope: string; observatory: string; width: number; height: number; exposure: number; omega: number; stellar: Record<string, number>;
  //observer mid transit prior replaces fitted value
  mid_transit?: number; mid_transit_uncertainty?: number; mid_transit_source?: string };

export type ObservationSettings = {
  planetary_parameters?: import("./planet-parameters").PlanetaryParameters | null;
  planetary_parameter_sources?: import("./planet-parameters").ParameterSources;
  candidate_parameter_draft?: import("./planet-parameters").CandidateParameterDraft;
  pixel_scale?: number | null;
  planet_name: string;
  pixel_binning: string;
  filter_name: string;
  latitude: number | null;
  longitude: number | null;
  elevation: number | null;
  filter_min_nm: number | null;
  filter_max_nm: number | null;
  //observer mid transit prior, rest stays nasa
  mid_transit?: number; mid_transit_uncertainty?: number; mid_transit_source?: string;
  //period published with that time
  mid_transit_period?: number; mid_transit_period_uncertainty?: number;
};

export type ReductionSelection = ObservationSettings & {
  green_channel_confirmed?: boolean;
  reference_frame: string;
  target: Pixel;
  comparisons: Pixel[];
  excluded_frames: string[];
};

export type FramePreparation = {
  state: "idle" | "queued" | "preparing" | "succeeded" | "failed";
  first_rise_failed?: boolean;
  revision: string; completed: number; total: number; message?: string;
  frames: Record<string, { view: "uploaded" | "calibrated"; calibration?: import("./reference-aids").CalibrationReport;
    calibration_error?: string; warning?: string | null; uploaded_warning?: string | null; screening?: ObservationReview["frames"][number]["screening"] }>;
};

export type ObservationReview = {
  //selection this observation last ran with
  previous_selection?: Partial<ReductionSelection>;
  minimum_fit_frames?: number;
  target_metadata?: import("./planet-recommendation").TargetMetadata[];
  noirlab_layout?: string;
  gain_groups?: Record<string, number>[];
  submission_setup?: { status: "automatic" | "manual"; camera?: string; message?: string };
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
    uploaded_warning?: string | null;
    calibration_error?: string;
    calibration?: import("./reference-aids").CalibrationReport;
    view?: "uploaded" | "calibrated";
    bayer_pattern?: string;
    screening?: { background_adu?: number; background_noise_adu?: number; background_difference_adu?: number; unit?: string; background_group_count: number; background_deviation: number | null; sequence_warning: string | null; star_warning?: string | null; star_fraction?: number; star_signal_adu?: number; rise_screening?: number; rise_warning?: string; unavailable?: string; pixel_basis?: "uploaded" | "calibrated" };
  }[];
  settings: ObservationSettings;
  settings_sources?: Partial<Record<keyof ObservationSettings, { kind: "header" | "assumed" | "missing"; detail: string; url?: string; aliases?: string[] }>>;
  filter_passbands?: Record<string, [number, number]>;
  telescope: string;
  calibrations: { darks: boolean; flats: boolean; biases: boolean };
  calibration_review?: { counts: { darks: number; flats: number; biases: number }; skipped: { file: string; kind: string; reason: string }[] };
  filters: string[];
  frame_preparation?: FramePreparation;
  on_demand_calibration?: boolean;
};
