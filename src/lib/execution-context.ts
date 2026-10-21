"use client";
import { createContext } from "react";
/** The standalone browser workspace supplies this to shared review controls. */
export const ExecutionContext = createContext<"server" | "browser">("server");
