import { HCB_DONATION_URL } from "@/lib/nonprofit";

export function GET() {
  return Response.redirect(HCB_DONATION_URL, 307);
}
