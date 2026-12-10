"use client";

import { ReactNode } from "react";

import { AuthGate } from "@/components/AuthGate";

export default function ProjectsLayout({ children }: { children: ReactNode }) {
  return <AuthGate>{children}</AuthGate>;
}
