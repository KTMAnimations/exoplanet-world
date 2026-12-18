import { rawArchiveRoutes } from "@/lib/raw-archive-route";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const routes = rawArchiveRoutes("noirlab");

export async function GET(request: Request) { return routes.GET(request); }
export async function POST(request: Request) { return routes.POST(request); }
export async function PUT(request: Request) { return routes.PUT(request); }
