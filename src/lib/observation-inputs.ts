export type ObservationInputs = {
  expired: boolean;
  restore: "archive" | "upload";
  expired_at?: number | null;
  last_used_at?: number;
  expires_at: number | null;
};
