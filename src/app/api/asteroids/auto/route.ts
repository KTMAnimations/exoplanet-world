import { discoveryError, requireDiscovery } from "@/lib/discovery-access";
import { forwardAutomatic } from "@/lib/asteroid-automatic";
import { query } from "@/lib/db";

export const dynamic = "force-dynamic";
const DEVICE = /^device-([a-f0-9-]{36})-[0-9]+$/;

/** This account's automatic search: browsers and helper computers. */
export async function GET(request: Request) {
  try {
    const user = await requireDiscovery("Asteroids");
    const response = await forwardAutomatic(request, user.id, "auto", null);
    if (!response.ok) return response;
    const summary = await response.json() as { contributors: { key: string; device_name?: string }[] };
    const devices = [...new Set(summary.contributors.map(c => c.key.match(DEVICE)?.[1]).filter(Boolean))];
    if (devices.length) {
      const names = new Map((await query<{ id: string; name: string }>("SELECT id::text, name FROM local_devices WHERE user_id = $1 AND id = ANY($2::uuid[])", [user.id, devices])).rows.map(row => [row.id, row.name]));
      for (const contributor of summary.contributors) {
        const id = contributor.key.match(DEVICE)?.[1];
        if (id) contributor.device_name = names.get(id) ?? "Removed computer";
      }
    }
    return Response.json(summary, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) { return discoveryError(error); }
}
