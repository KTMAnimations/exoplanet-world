import { NextResponse } from "next/server";
import { requireUser } from "@/lib/session";
import { observationHistory } from "@/lib/observation-history";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const user = await requireUser();
    const history = await observationHistory(user.id, false);
    return NextResponse.json({ observations: history.filter(item => item.submitted).map(item => ({
      id: item.id, target: item.target, telescope: item.telescope, observedAt: item.observedAt, state: item.state, submitted: item.submitted,
    })) },
      { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not check your submitted observations." }, { status: 502 });
  }
}
