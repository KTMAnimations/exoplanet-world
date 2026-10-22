import fields from "../../services/worker/app/planet-parameter-fields.json" with { type: "json" };
import { planetCatalogKey } from "./finder-chart.ts";
import { catalogHost } from "./reference-aids.ts";

export type ParameterField = { name: string; coordinate?: string; uncertainty?: boolean; optional?: boolean;
  min?: number; max?: number; exclusiveMin?: boolean; exclusiveMax?: boolean };
export type PlanetaryParameters = Record<string, string | number | null>;
export type ParameterSource = { label: string; url: string; column: string; retrieved_at: string; note?: string };
export type ParameterSources = Record<string, ParameterSource>;
export type CandidateParameterDraft = { planet: string; values: PlanetaryParameters; sources: ParameterSources; warnings: string[]; loaded: boolean };
export const parameterFields = fields as ParameterField[];
export const isCandidate = (name: string) => /^(toi|koi|epic)\d+\.\d{2}$/.test(planetCatalogKey(name));
export const candidateInformationPrefix = "Insufficient candidate information: ";
export const candidateInformationMessage = "We don't have enough stellar and orbital information to complete a full EXOTIC fit for this candidate. The images may still be usable. In Select stars, load the available catalog values and review the missing fit parameters to continue.";
export const candidateParametersRequired = candidateInformationPrefix + candidateInformationMessage;

export function validParameterValue(field: ParameterField, value: unknown): boolean {
  if (typeof value !== "number" || !Number.isFinite(value)) return false;
  if (field.uncertainty) value = Math.abs(value);
  const numeric = value as number;
  return !(field.uncertainty && numeric <= 0
    || field.min !== undefined && (field.exclusiveMin ? numeric <= field.min : numeric < field.min)
    || field.max !== undefined && (field.exclusiveMax ? numeric >= field.max : numeric > field.max));
}

export function parameterSources(input: unknown): ParameterSources {
  if (!input || typeof input !== "object" || Array.isArray(input)) return {};
  const result: ParameterSources = {};
  for (const field of parameterFields) {
    const value = (input as Record<string, unknown>)[field.name] as ParameterSource | undefined;
    if (value && typeof value.label === "string" && value.label.length <= 120
      && typeof value.url === "string" && value.url.length <= 1500 && /^https:\/\//.test(value.url)
      && typeof value.column === "string" && value.column.length <= 150
      && typeof value.retrieved_at === "string" && Number.isFinite(Date.parse(value.retrieved_at))
      && (value.note == null || typeof value.note === "string" && value.note.length <= 300)) {
      result[field.name] = { label: value.label, url: value.url, column: value.column, retrieved_at: value.retrieved_at, ...(value.note ? { note: value.note } : {}) };
    }
  }
  return result;
}

export function candidateParameterDraft(input: unknown, planet: string): CandidateParameterDraft | undefined {
  if (!isCandidate(planet) || !input || typeof input !== "object" || Array.isArray(input)) return;
  const draft = input as CandidateParameterDraft;
  if (typeof draft.planet !== "string" || planetCatalogKey(draft.planet) !== planetCatalogKey(planet)
    || !draft.values || typeof draft.values !== "object" || Array.isArray(draft.values)) return;
  const values: PlanetaryParameters = { "Planet Name": planet, "Host Star Name": catalogHost(planet) };
  const host = draft.values["Host Star Name"];
  if (typeof host === "string" && host.trim() && host.length <= 80 && !/[\u0000-\u001f\u007f/\\]/.test(host)) values["Host Star Name"] = host.trim();
  for (const field of parameterFields) {
    const value = draft.values[field.name];
    values[field.name] = typeof value === "number" && Number.isFinite(value) || typeof value === "string" && value.length <= 80 ? value : null;
  }
  return { planet, values, sources: parameterSources(draft.sources), loaded: draft.loaded === true,
    warnings: Array.isArray(draft.warnings) ? draft.warnings.filter((value): value is string => typeof value === "string" && value.length <= 500).slice(0, 10) : [] };
}

export function validatePlanetParameters(input: unknown, planet: string): PlanetaryParameters {
  if (!isCandidate(planet) || !input || typeof input !== "object" || Array.isArray(input)
    || Object.keys(input).length > 80) throw new Error("Fit parameters must name the selected candidate exactly.");
  const data = input as Record<string, unknown>;
  if (typeof data["Planet Name"] !== "string" || planetCatalogKey(data["Planet Name"]) !== planetCatalogKey(planet)) {
    throw new Error("Fit parameters must name the selected candidate exactly.");
  }
  const host = data["Host Star Name"] ?? catalogHost(planet);
  if (typeof host !== "string" || !host.trim() || host.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(host)) throw new Error("Invalid host star name in fit parameters.");
  const result: PlanetaryParameters = { "Planet Name": planet, "Host Star Name": host.trim() };
  const invalid: string[] = [];
  for (const field of parameterFields) {
    let value = data[field.name];
    if (value == null && field.optional) { result[field.name] = null; continue; }
    if (typeof value === "string" && field.coordinate) {
      const match = value.trim().match(/^([+-]?)(\d{1,3}):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$/);
      if (match && Number(match[3]) < 60 && Number(match[4]) < 60) {
        const degrees = (Number(match[2]) + Number(match[3])/60 + Number(match[4])/3600) * (match[1] === "-" ? -1 : 1);
        value = field.coordinate === "ra" ? degrees * 15 : degrees;
      }
    }
    if (typeof value === "number" && field.uncertainty) value = Math.abs(value);
    if (!validParameterValue(field, value)) invalid.push(field.name);
    else result[field.name] = value as number;
  }
  if (invalid.length) throw new Error(`Missing or invalid fit parameters: ${invalid.join("; ")}`);
  return result;
}

export function importPlanetParameters(input: unknown, planet: string): PlanetaryParameters {
  const data = input && typeof input === "object" && "planetary_parameters" in input ? input.planetary_parameters : input;
  return validatePlanetParameters(data, planet);
}

export function planetParameterTemplate(planet: string) {
  return { planetary_parameters: { "Planet Name": planet, "Host Star Name": catalogHost(planet),
    ...Object.fromEntries(parameterFields.map(field => [field.name, null])) } };
}
