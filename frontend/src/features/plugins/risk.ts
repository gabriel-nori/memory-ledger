import type { BadgeTone } from "@/components";
import type { PluginStatus, Risk } from "./types";

export const STATUS_TONE: Record<PluginStatus, BadgeTone> = {
  enabled: "success",
  disabled: "neutral",
  failed: "danger",
};

export const RISK_TONE: Record<Risk, BadgeTone> = { low: "success", medium: "warn", high: "danger" };
