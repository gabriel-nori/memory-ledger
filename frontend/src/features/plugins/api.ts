/**
 * The plugin routes, through the one client (`@/api/client`), kept here so the
 * feature owns its endpoints without growing the shared `api` object.
 */
import { ApiError, BASE, get, post } from "@/api/client";
import type {
  InstallResult,
  InstallSession,
  PendingDecision,
  PendingPayload,
  PendingRequest,
  PermissionRow,
  PermissionState,
  PluginDetail,
  PluginList,
} from "./types";

export const EVENTS_URL = "/api/plugins/events";

export const pluginsApi = {
  list: (signal?: AbortSignal) => get<PluginList>("/api/plugins", undefined, signal),
  pending: (signal?: AbortSignal) => get<PendingPayload>("/api/plugins/pending", undefined, signal),
  detail: (id: string, signal?: AbortSignal) => get<PluginDetail>("/api/plugin", { id }, signal),
  answer: (pendingId: string, decision: PendingDecision) =>
    post<{ ok: boolean; pending: PendingRequest; decision: PendingDecision }>(
      `/api/plugins/pending/${encodeURIComponent(pendingId)}`,
      { decision },
    ),
  setPermission: (id: string, permission: string, state: PermissionState) =>
    post<{ ok: boolean; permissions: PermissionRow[] }>("/api/plugin-permission", {
      id,
      permission,
      state,
    }),
  revoke: (id: string, permission = "") =>
    post<{ ok: boolean; revoked: string[]; permissions: PermissionRow[] }>("/api/plugin-revoke", {
      id,
      permission,
    }),
  enable: (id: string, enabled: boolean) =>
    post<{ ok: boolean; status: string; error: string }>("/api/plugin-enable", { id, enabled }),
  remove: (id: string) => post<{ ok: boolean; backup: string | null }>("/api/plugin-remove", { id }),
  evaluateSource: (source: string, ref = "") =>
    post<InstallSession>("/api/plugin-evaluate", { source, ref }),
  evaluateUpload: async (file: File): Promise<InstallSession> => {
    const res = await fetch(`${BASE}/api/plugin-upload`, {
      method: "POST",
      headers: { "content-type": "application/zip" },
      body: file,
    });
    let payload: (Partial<InstallSession> & { error?: string }) | null = null;
    try {
      payload = await res.json();
    } catch {
      /* handled below */
    }
    if (!res.ok || !payload || payload.ok === false) {
      throw new ApiError(payload?.error || `upload failed (${res.status})`, res.status);
    }
    return payload as InstallSession;
  },
  installPicked: (session: string, plugins: { id: string; sha256: string }[]) =>
    post<{ ok: boolean; results: InstallResult[] }>("/api/plugin-install", { session, plugins }),
  cancelInstall: (session: string) => post("/api/plugin-install-cancel", { session }),
};
