import { useState } from "react";
import { useMeta } from "@/api/MetaContext";
import { pluginsApi } from "./api";
import { PermissionPrompt } from "./PermissionPrompt";
import { usePendingRequests } from "./usePendingRequests";
import type { PendingDecision } from "./types";

/**
 * Mounted once in the shell, so the popup appears whatever section is open.
 * Shows the oldest waiting request; answering or dismissing it moves to the
 * next. A dismissed request is only hidden here: the plugin's call keeps
 * waiting until it times out, and the request still shows in Plugins.
 */
export function PermissionPromptHost() {
  const { writable } = useMeta();
  const pending = usePendingRequests();
  const [hidden, setHidden] = useState<Set<string>>(() => new Set());

  const hide = (id: string) => setHidden((s) => new Set(s).add(id));
  const queue = pending.requests.filter((r) => !hidden.has(r.id));
  const current = queue[0];
  if (!current) return null;

  const decide = async (decision: PendingDecision) => {
    try {
      await pluginsApi.answer(current.id, decision);
    } catch (err) {
      // Gone (answered elsewhere or timed out) is not worth keeping a popup open for.
      if (err instanceof Error && /no pending request|already answered/.test(err.message)) {
        hide(current.id);
        pending.refresh();
        return;
      }
      throw err;
    }
    hide(current.id);
    pending.refresh();
  };

  return (
    <PermissionPrompt
      key={current.id}
      request={current}
      queued={queue.length - 1}
      writable={writable}
      onDecide={decide}
      onDismiss={() => hide(current.id)}
    />
  );
}
