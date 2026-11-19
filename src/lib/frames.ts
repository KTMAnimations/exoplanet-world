
export type FramePreview = {
  frame_review_revision: string;
  calibration: import("./reference-aids").CalibrationReport;
  preview_view?: "uploaded" | "calibrated";
  resolution?: "preview";
  sample_method?: "mean";
  sample_stride?: number;
  source_width?: number;
  source_height?: number;
  index: number;
  file: string;
  width: number;
  height: number;
  minimum: number;
  maximum: number;
  constant: boolean;
  maximum_percent: number;
  warning: string | null;
  overexposed_percent: number | null;
  mean: number;
  unit: string;
  fits_header?: string;
  chart_orientation?: string | null;
  color_processing?: string | null;
  auto_limits: [number, number];
  pixels: { encoding: "base64"; dtype: "float64-le" | "float32-le"; data: string };
  histogram: { counts: number[]; minimum: number; maximum: number };
};
