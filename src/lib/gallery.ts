export type PublicContribution = {
  id: string;
  target: string;
  telescope: string | null;
  observedAt: string | null;
  frameCount: number | null;
  observerCode: string;
  secondaryObserverCode: string | null;
  submittedAt: string | null;
  receiptUrl: string;
  sourceUrl: string | null;
  plotUrl: string;
  recordLabel: string;
  directRecord: boolean;
  source: "exoplanet-world" | "imported";
};
