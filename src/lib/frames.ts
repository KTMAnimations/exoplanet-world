
export type FramePreview = {
  frame_review_revision: string;
  calibration: import("./reference-aids").CalibrationReport;
  preview_view?: "uploaded" | "calibrated";
  index: number;
  file: string;
  image: string;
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
  color_processing?: string | null;
  auto_limits: [number, number];
  pixels: { encoding: "base64"; dtype: "float64-le"; data: string };
  histogram: { counts: number[]; minimum: number; maximum: number };
};
