import { Button } from "@/components";
import type { PendingDecision } from "./types";
import "./plugins.css";

/**
 * The four answers, in the order and words the owner chose (Android-style).
 * "Desta vez" releases only the waiting call; "sempre" also saves the decision.
 */
export const DECISIONS: { value: PendingDecision; label: string; variant: "default" | "primary" | "danger" }[] = [
  { value: "allow_once", label: "Permitir desta vez", variant: "default" },
  { value: "allow_always", label: "Permitir sempre", variant: "primary" },
  { value: "block_once", label: "Bloquear desta vez", variant: "default" },
  { value: "block_always", label: "Bloquear sempre", variant: "danger" },
];

export interface DecisionButtonsProps {
  onDecide: (decision: PendingDecision) => void;
  disabled?: boolean;
  /** The decision being sent, so its button says so. */
  busy?: PendingDecision | null;
}

/** One column on a phone, two by two from a small tablet up. */
export function DecisionButtons({ onDecide, disabled, busy }: DecisionButtonsProps) {
  return (
    <div className="ml-plugins__decide" role="group" aria-label="Responder ao pedido">
      {DECISIONS.map((d) => (
        <Button
          key={d.value}
          variant={d.variant}
          disabled={disabled || !!busy}
          onClick={() => onDecide(d.value)}
        >
          {busy === d.value ? "enviando…" : d.label}
        </Button>
      ))}
    </div>
  );
}
