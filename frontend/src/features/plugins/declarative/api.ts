/** The plugin UI routes (`scripts/brain_api/plugin_ui_api.py`). */
import { ApiError, get, post } from "@/api/client";
import type { PluginUIPayload, PluginUISummary, RunRequest, RunResult } from "./types";

export const pluginUiApi = {
  list: (signal?: AbortSignal) =>
    get<{ ok: boolean; plugins: PluginUISummary[] }>("/api/plugin-ui", undefined, signal),
  pages: (pluginId: string, signal?: AbortSignal) =>
    get<PluginUIPayload>(`/api/plugin-ui/${encodeURIComponent(pluginId)}`, undefined, signal),
  /**
   * Run a block's action. A refusal (`ok: false`) comes back as a result, not a
   * throw, so the block can show the plugin's reason next to itself.
   */
  run: async (pluginId: string, req: RunRequest, signal?: AbortSignal): Promise<RunResult> => {
    try {
      return await post<RunResult>(`/api/plugin-ui/${encodeURIComponent(pluginId)}/run`, req, signal);
    } catch (err) {
      if (err instanceof ApiError) return { ok: false, error: err.message };
      throw err;
    }
  },
};
