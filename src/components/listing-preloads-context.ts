"use client";
import { createContext } from "react";
import type { ListingPreloads } from "@/lib/listing-preloads";

export const ListingPreloadsContext = createContext<ListingPreloads | null>(null);
