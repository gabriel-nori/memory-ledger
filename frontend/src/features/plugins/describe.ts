/** Plain words for a permission, so the popup says what the plugin wants to do. */

const WHAT: Record<string, [string, string]> = {
  // perm: [with a scope, without one]
  net: ["acessar a internet em {scope}", "acessar qualquer endereço na internet"],
  "fs.read": ["ler arquivos em {scope}", "ler qualquer arquivo"],
  "fs.write": ["gravar arquivos em {scope}", "gravar em qualquer arquivo"],
  subprocess: ["executar o programa {scope}", "executar qualquer programa"],
  "token.read": ["ler o token {scope}", "ler qualquer token"],
  "message.send": ["enviar mensagens para {scope}", "enviar mensagens para qualquer canal"],
  "node.write": ["criar nós no cérebro", "criar nós no cérebro"],
  "task.write": ["criar e concluir tarefas", "criar e concluir tarefas"],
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
