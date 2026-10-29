type Properties = Record<string, unknown>;
export type BokehModel = { id: string; type: string; document?: { clear(): void }; visible: boolean };
export type BokehSource = BokehModel & { data: Record<string, number[] | string[]>;
  selected: { indices: number[]; properties: { indices: { change: { connect(callback: () => void): void } } } } };
export type BokehFigure = BokehModel & {
  x_range: BokehModel; toolbar: Properties; xaxis: Properties; yaxis: Properties; grid: Properties; legend: BokehModel & Properties;
  title: { text: string }; reset: { emit(): void };
  scatter(x: Properties, y: Properties, options: Properties): BokehModel;
  quad(options: Properties): BokehModel;
  line(x: Properties, y: Properties, options: Properties): BokehModel;
  segment(x0: Properties, y0: Properties, x1: Properties, y1: Properties, options: Properties): BokehModel;
  add_tools(...tools: BokehModel[]): void; add_layout(model: BokehModel, side?: string): void; remove_layout(model: BokehModel): void;
};
export type BokehView = { model: BokehModel; ready: Promise<void>; remove(): void; export(type: "png", hidpi: boolean): { to_blob(): Promise<Blob> } };
type Constructor<T = BokehModel> = new (properties: Properties) => T;
export type BokehLibrary = {
  version: string; documents: { clear(): void }[];
  ColumnDataSource: Constructor<BokehSource>; Range1d: Constructor; Span: Constructor;
  HoverTool: Constructor; TapTool: Constructor; NumeralTickFormatter: Constructor; BasicTicker: Constructor; FixedTicker: Constructor;
  Plotting: { figure(options: Properties): BokehFigure; gridplot(figures: BokehFigure[][], options: Properties): BokehModel;
    show(model: BokehModel, element: HTMLElement): Promise<BokehView> };
};
declare global { interface Window { Bokeh?: BokehLibrary } }
let pending: Promise<BokehLibrary> | undefined;

async function script(file: string) {
  await new Promise<void>((resolve, reject) => {
    const node = document.createElement("script");
    node.src = `/api/plots/bokeh/3.4.1/${file}`;
    node.onload = () => resolve(); node.onerror = () => { node.remove(); reject(new Error("Plotting library unavailable.")); };
    document.head.append(node);
  });
}
export function loadBokeh() {
  pending ??= (async () => {
    if (!window.Bokeh) await script("bokeh.min.js");
    if (window.Bokeh?.version !== "3.4.1") throw new Error("Unexpected plotting library version.");
    if (!window.Bokeh.Plotting) await script("bokeh-api.min.js");
    return window.Bokeh;
  })().catch(error => { pending = undefined; throw error; });
  return pending;
}

export function disposeBokeh(library: BokehLibrary, view: BokehView) {
  const document = view.model.document;
  view.remove(); document?.clear();
  const index = document ? library.documents.indexOf(document) : -1;
  if (index >= 0) library.documents.splice(index, 1);
}
