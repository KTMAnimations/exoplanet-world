import fields from "../../services/worker/app/planet-parameter-fields.json" with { type: "json" };
import { planetCatalogKey } from "./finder-chart.ts";
import { catalogHost } from "./reference-aids.ts";

type ParameterField = { name: string; coordinate?: string; uncertainty?: boolean; optional?: boolean;
  min?: number; max?: number; exclusiveMin?: boolean; exclusiveMax?: boolean };
export type PlanetaryParameters = Record<string, string | number | null>;
export const parameterFields = fields as ParameterField[];
export const isCandidate = (name: string) => /^(toi|koi|epic)\d+\.\d{2}$/.test(planetCatalogKey(name));
export const candidateInformationPrefix = "Insufficient candidate information: ";
export const candidateInformationMessage = "We don't have enough stellar and orbital information to complete a full EXOTIC fit for this candidate. The images may still be usable. Import a complete parameter set in Select stars to continue.";
export const candidateParametersRequired = candidateInformationPrefix + candidateInformationMessage;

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
    if (typeof value !== "number" || !Number.isFinite(value) || field.uncertainty && value <= 0
      || field.min !== undefined && (field.exclusiveMin ? value <= field.min : value < field.min)
      || field.max !== undefined && (field.exclusiveMax ? value >= field.max : value > field.max)) invalid.push(field.name);
    else result[field.name] = value;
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
