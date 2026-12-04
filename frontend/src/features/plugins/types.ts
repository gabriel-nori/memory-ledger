/** The shapes `scripts/brain_api/plugins_api.py` answers (docs/plugins.md). */

export type PermissionState = "undecided" | "allow_always" | "block_always";
export type PendingDecision = "allow_once" | "allow_always" | "block_once" | "block_always";
export type PluginStatus = "enabled" | "disabled" | "failed";
export type Risk = "low" | "medium" | "high";

export interface PermissionRow {
  /** `perm[:scope]`, e.g. `net:api.slack.com`. */
  permission: string;
  /** False for a saved decision the manifest does not cover (always blocked anyway). */
  declared: boolean;
  state: PermissionState;
}

export interface PendingRequest {
  id: string;
  plugin: string;
  /** The plugin's display name, or its id when the manifest cannot be read. */
  name: string;
  perm: string;
  scope: string | null;
  permission: string;
  ts: string;
  context: string;
  decision: PendingDecision | null;
  /** When the waiting call gives up and blocks this once. */
  expires_at: string | null;
  expired: boolean;
}

export interface PendingPayload {
  ok: boolean;
  pending: PendingRequest[];
  /** The live (not expired) ones. */
  count: number;
}

export interface PluginSummary {
  id: string;
  name?: string;
  version?: string;
  description?: string;
  status?: PluginStatus;
  error?: string;
  risk?: Risk;
  source?: string;
  installed_at?: string;
  manifest_error?: string;
  permissions: PermissionRow[];
  pending: number;
}

export interface PluginList {
  ok: boolean;
  plugins: PluginSummary[];
  pending: number;
  plugins_off: boolean;
}

export interface Finding {
  file: string;
  line: number;
  kind: string;
  severity: Risk;
  detail: string;
}

export interface EvalReport {
  id: string;
  version: string;
  name?: string;
  risk: Risk;
  findings: Finding[];
  findings_total?: number;
  declared: string[];
  detected: { perm: string; scope: string | null; via: "ctx" | "direct" }[];
  files: { path: string; size?: number }[];
  sha256: string;
  ts: string;
}

export interface AuditEntry {
  ts: string;
  plugin: string;
  perm: string;
  scope: string | null;
  decision: string;
  event: string;
  reason?: string;
  context?: string;
}

export interface PluginDetail {
  ok: boolean;
  plugin: PluginSummary & {
    api?: number;
    entry?: string;
    manifest_version?: string;
    updated_at?: string;
    failed_at?: string;
  };
  config: Record<string, unknown>;
  permissions: PermissionRow[];
  report: EvalReport | null;
  pending: PendingRequest[];
  audit: AuditEntry[];
  backups: { name: string; removed: boolean; at: string }[];
  plugins_off: boolean;
}
