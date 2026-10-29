import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { forwardMoons, moonsError, moonsHeaders } from "@/lib/moons-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const user = await requireUser();
    const enabled = (process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) === "true";
    if (!enabled) return Response.json({ enabled: false, devices: [] }, { headers: moonsHeaders });
    const records = await query<{ id: string; name: string; port: number; last_seen_at: string }>(
      "SELECT id, name, port, last_seen_at FROM local_devices WHERE user_id = $1 AND revoked_at IS NULL AND expires_at > now() AND token_hash NOT LIKE 'browser:%' ORDER BY last_seen_at DESC NULLS LAST LIMIT 32", [user.id]);
    const devices = [];
    // Keep authenticated status fan-out bounded even for larger contributor accounts.
    for (let offset = 0; offset < records.rows.length; offset += 8) {
      devices.push(...await Promise.all(records.rows.slice(offset, offset + 8).map(async device => {
        try {
          const response = await forwardMoons(request, ["status"], device.id);
          if (!response.ok) return { ...device, moons: null };
          const status = await response.json();
          return { ...device, moons: { submitted: status.peer.submitted, current_submitted: status.peer.current_submitted ?? null,
            active: status.peer.active && Date.now() / 1000 - status.peer.seen < 45,
            tasks: status.assignments.length, recent: status.recent ?? [], previous: status.previous ?? [] } };
        } catch { return { ...device, moons: null }; }
      })));
    }
    return Response.json({ enabled, devices }, { headers: moonsHeaders });
  } catch (error) { return moonsError(error); }
}
