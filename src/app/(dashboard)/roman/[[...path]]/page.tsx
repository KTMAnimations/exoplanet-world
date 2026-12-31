import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { RomanGrant, RomanPassword } from "@/components/roman/access";
import { ReleaseWatch } from "@/components/roman/release-watch";
import { RomanWorkspace } from "@/components/roman/workspace";
import { romanAccessExpires } from "@/lib/roman-access";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Private workspace | Exoplanet World",
  robots: { index: false, follow: false },
};

export default async function RomanPage({ params, searchParams }: {
  params: Promise<{ path?: string[] }>;
  searchParams: Promise<{ product?: string | string[] }>;
}) {
  const { path = [] } = await params;
  const watch = path.length === 1 && path[0] === "watch";
  const create = path.length === 1 && path[0] === "new";
  if (!watch && !create && path.length && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(path[0])) notFound();
  if (path.length > 1 && !(path.length === 3 && path[1] === "results" && /^[0-9a-f]{24}$/.test(path[2]))) notFound();
  const expires = await romanAccessExpires();
  if (!expires) return <RomanPassword />;
  return <RomanGrant expires={expires}>
    {watch ? <ReleaseWatch catalogFirst={(await searchParams).product === "catalog"} /> : <RomanWorkspace path={path} />}
  </RomanGrant>;
}
