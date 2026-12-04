import { useEffect, useState } from "react";
import { usePolling } from "@/hooks/usePolling";
import { EVENTS_URL, pluginsApi } from "./api";
import type { PendingPayload, PendingRequest } from "./types";

/** How often to ask when there is no event stream. Cheap: one small JSON file. */
export const POLL_MS = 3000;

export interface PendingState {
  /** The live requests, oldest first. Expired ones are no longer waited on. */
  requests: PendingRequest[];
  /** "sse" while the event stream is up, "poll" otherwise. */
  mode: "sse" | "poll";
  error: string | null;
  refresh: () => void;
}

const canStream = () => typeof window !== "undefined" && typeof window.EventSource === "function";

function live(payload: PendingPayload | null): PendingRequest[] {
  return (payload?.pending ?? [])
    .filter((r) => !r.expired && !r.decision)
    .sort((a, b) => a.ts.localeCompare(b.ts));
}

/**
 * The permission requests waiting for the owner.
 *
 * A plugin call blocks for up to 120 s waiting on this, so the popup must hear
 * about it quickly: the server pushes the set over Server-Sent Events, and
 * where EventSource is missing (or the stream closes for good) this falls back
 * to polling `/api/plugins/pending`. EventSource reconnects by itself after the
 * server ends a stream, so a closed stream only means "poll" when the browser
 * gave up on it.
 */
export function usePendingRequests(enabled = true): PendingState {
  const [mode, setMode] = useState<"sse" | "poll">(canStream() ? "sse" : "poll");
  const [pushed, setPushed] = useState<PendingPayload | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    if (!enabled || mode !== "sse") return;
    const es = new window.EventSource(EVENTS_URL);
    es.addEventListener("pending", (e) => {
      try {
        setPushed(JSON.parse((e as MessageEvent<string>).data) as PendingPayload);
      } catch {
        /* a torn event: the next one carries the whole set again */
      }
    });
    es.onerror = () => {
      if (es.readyState === window.EventSource.CLOSED) setMode("poll");
    };
    return () => es.close();
  }, [enabled, mode, nonce]);

  const polled = usePolling<PendingPayload>((signal) => pluginsApi.pending(signal), {
    intervalMs: POLL_MS,
    enabled: enabled && mode === "poll",
  });

  const refresh = () => {
    if (mode === "poll") polled.refresh();
    else setNonce((n) => n + 1);
  };

  return {
    requests: live(mode === "sse" ? pushed : polled.data),
    mode,
    error: mode === "poll" ? polled.error : null,
    refresh,
  };
}
