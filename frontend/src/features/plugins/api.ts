/**
 * The plugin routes, through the one client (`@/api/client`), kept here so the
 * feature owns its endpoints without growing the shared `api` object.
 */
import { get, post } from "@/api/client";
import type {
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
};
