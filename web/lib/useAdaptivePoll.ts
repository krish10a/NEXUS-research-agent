"use client";

import { useEffect, useState } from "react";

export type PollMode = "RUNNING" | "WAITING_QUOTA" | "IDLE" | "TERMINAL";

/**
 * Adaptive polling hook protecting Neon CU-hours and Vercel CPU:
 * - RUNNING: 3s
 * - WAITING_QUOTA: 10s
 * - IDLE/TERMINAL or tab hidden: paused (false)
 */
export function useAdaptivePoll(mode: PollMode): number | false {
  const [hidden, setHidden] = useState(false);

  useEffect(() => {
    const onVisibility = () => setHidden(document.hidden);
    onVisibility();
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, []);

  if (hidden) return false;
  if (mode === "RUNNING") return 3000;
  if (mode === "WAITING_QUOTA") return 10000;
  return false;
}
