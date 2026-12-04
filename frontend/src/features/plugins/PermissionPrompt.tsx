import { useEffect, useState } from "react";
import { Badge, Modal, StatusMessage } from "@/components";
import { DecisionButtons } from "./DecisionButtons";
import { describePermission, secondsLeft } from "./describe";
import type { PendingDecision, PendingRequest } from "./types";
import "./plugins.css";

export interface PermissionPromptProps {
  request: PendingRequest;
  /** How many more are waiting behind this one. */
  queued: number;
  writable: boolean;
  onDecide: (decision: PendingDecision) => Promise<void>;
  /** Close without answering: the call blocks once when its time runs out. */
  onDismiss: () => void;
}

/**
 * The popup a plugin's undecided permission opens: what it wants, why (the
 * context the call gave), how long the call will wait, and the four answers.
 *
 * Mobile-first: the buttons are full width and stacked on a phone, two by two
 * from 480 px up; the dialog never grows wider than the screen.
 */
export function PermissionPrompt({ request, queued, writable, onDecide, onDismiss }: PermissionPromptProps) {
  const [busy, setBusy] = useState<PendingDecision | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [left, setLeft] = useState(() => secondsLeft(request.expires_at));

  useEffect(() => {
    setBusy(null);
    setError(null);
    setLeft(secondsLeft(request.expires_at));
    const t = setInterval(() => setLeft(secondsLeft(request.expires_at)), 1000);
    return () => clearInterval(t);
  }, [request.id, request.expires_at]);

  const decide = async (d: PendingDecision) => {
    setBusy(d);
    setError(null);
    try {
      await onDecide(d);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(null);
    }
  };

  return (
    <Modal
      title={`${request.name} pede permissão`}
      subtitle={queued > 0 ? `mais ${queued} pedido(s) na fila` : undefined}
      onClose={onDismiss}
      width={440}
      depth={5}
    >
      <div className="ml-plugins__prompt">
        <p className="ml-plugins__prompt-what">
          O plugin <b>{request.name}</b> quer {describePermission(request.perm, request.scope)}.
        </p>
        <p>
          <Badge tone="accent">
            <code>{request.permission}</code>
          </Badge>{" "}
          {request.name !== request.plugin ? <span className="ml-plugins__muted">{request.plugin}</span> : null}
        </p>
        {request.context ? (
          <p className="ml-plugins__context">
            <span className="ml-plugins__muted">Contexto:</span> {request.context}
          </p>
        ) : null}
        {left !== null ? (
          <p className="ml-plugins__muted" aria-live="polite">
            {left > 0
              ? `A chamada espera mais ${left} s; sem resposta, fica bloqueada desta vez.`
              : "O tempo acabou: a chamada foi bloqueada desta vez."}
          </p>
        ) : null}
        {!writable ? (
          <StatusMessage tone="error">
            Servidor somente leitura (--no-write): responda pela linha de comando,{" "}
            <code>plugin.py permit --pending {request.id}</code>.
          </StatusMessage>
        ) : null}
        <DecisionButtons onDecide={decide} disabled={!writable || left === 0} busy={busy} />
        {error ? <StatusMessage tone="error">{error}</StatusMessage> : null}
        <p className="ml-plugins__muted ml-plugins__fine">
          &ldquo;Desta vez&rdquo; vale só para esta chamada e não é salvo. &ldquo;Sempre&rdquo; fica salvo e
          pode ser revogado em Plugins.
        </p>
      </div>
    </Modal>
  );
}
