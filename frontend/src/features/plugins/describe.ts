/** Plain words for a permission, so the popup says what the plugin wants to do. */

const WHAT: Record<string, [string, string]> = {
  // perm: [with a scope, without one]
  net: ["access the internet at {scope}", "access any address on the internet"],
  "fs.read": ["read files in {scope}", "read any file"],
  "fs.write": ["write files in {scope}", "write to any file"],
  subprocess: ["run the program {scope}", "run any program"],
  "token.read": ["read the token {scope}", "read any token"],
  "message.send": ["send messages to {scope}", "send messages to any channel"],
  "node.write": ["create nodes in the brain", "create nodes in the brain"],
  "task.write": ["create and complete tasks", "create and complete tasks"],
};

export function describePermission(perm: string, scope: string | null | undefined): string {
  const pair = WHAT[perm];
  if (!pair) return scope ? `${perm} (${scope})` : perm;
  return scope ? pair[0].replace("{scope}", scope) : pair[1];
}

/** Whole seconds left before `iso`, never below zero; null when unknown. */
export function secondsLeft(iso: string | null | undefined, now: number = Date.now()): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return null;
  return Math.max(0, Math.round((t - now) / 1000));
}
