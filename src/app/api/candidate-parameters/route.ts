import { autoImportCheck } from "@/lib/auto-import-check";
import { NextResponse } from "next/server";
import { candidateCatalogParameters } from "@/lib/candidate-catalog";
import { isCandidate } from "@/lib/planet-parameters";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const name = new URL(request.url).searchParams.get("name")?.trim() ?? "";
    if (name.length > 80 || !isCandidate(name)) return NextResponse.json({ error: "Enter a complete TOI, KOI or EPIC candidate designation." }, { status: 422 });
    if (new URL(request.url).searchParams.get("auto") === "true") {
      let published: string | undefined;
      const stopped = await autoImportCheck({ target: name }, planet => { published = planet; });
      return stopped ?? NextResponse.json({ ready: true, published }, { headers: { "Cache-Control": "no-store" } });
    }
    const catalog = await candidateCatalogParameters(name);
    //public catalog metadata for review forms
    const retryable = catalog.warnings.some(warning => warning.includes("could not be checked"));
    return NextResponse.json(catalog, { headers: { "Cache-Control": retryable ? "no-store" : "public, max-age=300" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Candidate catalogs could not be checked. Retry the lookup or enter the fit parameters below." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
