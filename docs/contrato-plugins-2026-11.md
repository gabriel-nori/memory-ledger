# Contrato: plugins do cérebro (2026-11-23)

Plano e contrato que alinham os agentes. Quem trabalha numa fase lê isto antes
de escrever código e **não muda o que está aqui sem avisar o dono**. Se uma
fase precisa de algo que o contrato não cobre, ela registra a lacuna no fim da
sua entrega em vez de inventar.

Nome: "plugin do cérebro" (brain plugin). Não confundir com o plugin do Claude
Code que instala o cérebro (`skills/`, `hooks/`) nem com os plugins "in-a-box".

## Decisões do dono (fechadas)

1. Qualquer plugin pode ser instalado, mas com **permissões granulares**
   declaradas no manifesto. O dono escolhe o que liberar. Permissão pedida sem
   decisão abre popup: *permitir desta vez / permitir sempre / bloquear desta
   vez / bloquear sempre* (como no Android). Avaliação prévia na instalação.
2. UI do plugin é **declarativa**.
3. Hooks de mensagem (`message.receive`, `message.send`), gatilhos
   customizáveis e extras (task/node/rule/skill/turno/settings.section).
4. Repositório: URL pública ou privada com o token configurado; update
   periódico **sempre pede aprovação**.
5. Cada fase = uma worktree/branch; PRs empilhados; sem push nem PR até o dono
   pedir; commits de montão, squash no merge.

## Regras do repo que valem aqui

CONTRIBUTING.md: stdlib only em `scripts/` e `hooks/` (exceção: `scripts/brain_api/`
e `frontend/`); hooks nunca chamam modelo; nunca apagar dados do usuário;
leituras grandes com `chars/budget/of/truncated/hint`; UTF-8 explícito em todo
`open()`/subprocess (`_textio.py`). UI: MUI, React+Vite, mobile-first, tema
escuro (regra `rule_user_ui-design-rules`). Testes sempre contra
`SECOND_BRAIN_HOME=/tmp/...`, nunca o cérebro real.

## Layout em disco

```
<home>/plugins/<id>/            # plugin instalado (nunca vai para o repo)
    plugin.yaml                 # manifesto
    main.py                     # entrada (opcional se só declarativo)
    ...
<home>/plugins/_state.json      # estado: habilitado, versão, origem
<home>/plugins/_permissions.json  # decisões por plugin (ver abaixo)
<home>/plugins/_pending.json    # pedidos de permissão pendentes
<home>/plugins/_eval/<id>.json  # relatório de avaliação
```

Código do engine: `scripts/plugins/` (pacote, stdlib only):
`manifest.py`, `registry.py`, `loader.py`, `permissions.py`, `ctx.py`,
`evaluate.py`, `install.py`, `hooks.py` (fase 3), `ui.py` (fase 4),
`triggers.py` (fase 5), `repo.py` (fase 6). CLI: `scripts/plugin.py`.
API HTTP: `scripts/brain_api/plugins_api.py`. Front: `frontend/src/features/plugins/`.

## Manifesto (`plugin.yaml`)

```yaml
id: slack-digest            # [a-z0-9-], único
name: Slack digest
version: 0.1.0              # semver
api: 1                      # versão do contrato ctx
entry: main.py              # módulo com register(ctx)
permissions:                # tudo que o plugin pode pedir
  - net:api.slack.com
  - task.write
hooks: []                   # fase 3
ui: []                      # fase 4
triggers: []                # fase 5
```

Parser YAML: o repo é stdlib only, então usar o mesmo parser mínimo já usado
nos triggers customizados (`scripts/custom_trigger.py`); se não servir, JSON
também é aceito (`plugin.json`). Manifesto inválido = instalação recusada.

## Permissões

Nomes: `net[:host]`, `fs.read[:path]`, `fs.write[:path]`, `subprocess[:cmd]`,
`token.read[:nome]`, `message.send[:canal]`, `node.write`, `task.write`.
Escopo é opcional; decisão de `net` sem escopo vale para qualquer host só se
foi dada sem escopo. Escopo mais específico vence.

Estados por (plugin, permissão, escopo): `undecided` | `allow_always` |
`block_always`. "Desta vez" nunca é salvo: vale só para a chamada pendente.

`permissions.check(plugin_id, perm, scope, *, interactive) -> "allow"|"block"`:

- `allow_always` → allow; `block_always` → block.
- `undecided` + interativo → cria pedido em `_pending.json`
  `{id, plugin, perm, scope, ts, context}`, **bloqueia a chamada** até
  resposta (timeout 120 s → block desta vez), devolve a decisão.
- `undecided` + headless (gatilho, agente sem tela) → block desta vez e
  um item no inbox do dono (nó `task` "Plugin X pediu Y").
- Permissão não declarada no manifesto → block sempre, sem popup.

Toda decisão e todo uso vão para o log `<home>/plugins/_audit.jsonl`
(plugin, perm, scope, decisão, ts). Revogar = voltar a `undecided`.

Limite honesto (documentar na UI): Python no mesmo processo não é sandbox.
Um plugin que importa `socket` direto contorna o `ctx`. O gate de avaliação
detecta esses usos (imports e chamadas de `socket`, `urllib`, `requests`,
`subprocess`, `os.system`, `open` fora do ctx, `ctypes`, `eval/exec`) e
mostra no relatório; permissão só vale para o que passa pela API.

## API `ctx` (api: 1)

Entregue à função `register(ctx)` do plugin:

| Chamada | Permissão |
|---|---|
| `ctx.net.get/post(url, ...)` | `net:<host>` |
| `ctx.fs.read(path)` / `ctx.fs.write(path, data)` | `fs.read` / `fs.write` |
| `ctx.run(cmd, args)` | `subprocess:<cmd>` |
| `ctx.token(name)` | `token.read:<name>` |
| `ctx.messages.send(channel, text)` | `message.send:<canal>` |
| `ctx.nodes.add/search/get` (add exige permissão) | `node.write` (add) |
| `ctx.tasks.add/list/complete` | `task.write` |
| `ctx.log(msg)`, `ctx.config` (dict do plugin), `ctx.store` (kv por plugin) | nenhuma |

Toda chamada passa por `permissions.check`. Erros: `PermissionBlocked`
(subclasse de `PluginError`). Plugin que levanta erro no `register` ou num hook
é **isolado** (marcado `failed` no `_state.json`, desligado), nunca derruba o
engine.

## Avaliação e instalação

`plugin.py install <zip|dir|url>` → extrai em diretório novo e vazio (nunca
executa nada da origem) → valida manifesto → analisa código (AST, sem
importar) → grava `_eval/<id>.json` com `{risk, findings[], declared, detected,
files, sha256}` → **mostra o relatório e exige aprovação do dono** (flag
`--yes` só em teste) → move para `<home>/plugins/<id>/` → estado `disabled`.
Habilitar é passo separado. Zip: rejeitar path traversal, symlinks, > 20 MB,
> 500 arquivos. Atualização guarda a versão anterior em
`<home>/plugins/_backup/<id>/<versão>/` (rollback: `plugin.py rollback <id>`).

Flag global `--no-plugins` (e `SECOND_BRAIN_NO_PLUGINS=1`) em `serve.py`,
`graph.py` e hooks: nada é carregado.

## Fases, dependências, donos

Cada fase: worktree própria em `../memory-ledger-wt-<nome>`, branch
`feat/plugins-<nome>`, commits de montão, testes em `tests/test_plugins_*.py`,
docs em `docs/plugins.md` (seção da fase). Sem push/PR.

| # | Branch | Parte de | Escopo | Arquivos próprios |
|---|---|---|---|---|
| 1 | `feat/plugins-core` | origin/main | manifesto, loader, registry, instalação zip, avaliação + aprovação, `--no-plugins`, rollback, `permissions.py` + `ctx.py` (sem popup: `undecided` interativo cai no fluxo de pendência via CLI) | `scripts/plugins/{manifest,registry,loader,permissions,ctx,evaluate,install}.py`, `scripts/plugin.py` |
| 2 | `feat/plugins-permission-ui` | 1 | endpoints (`GET /plugins`, `GET /plugins/pending`, `POST /plugins/pending/{id}` com `allow_once/allow_always/block_once/block_always`, revogar), SSE/polling para o popup, modal MUI mobile-first com os 4 botões, tela de gerência por plugin (permissões, habilitar, remover, relatório) | `scripts/brain_api/plugins_api.py`, `frontend/src/features/plugins/` |
| 3 | `feat/plugins-hooks` | 1 | `scripts/plugins/hooks.py`: `message.receive`, `message.send` (`before` pode alterar/bloquear, `after` observa), depois `task.*`, `node.*`, `rule.match`, `skill.run`, início/fim de turno do Agents, `settings.section`. Timeout 5 s por hook, falha isola o plugin. Hooks do engine (`hooks/`) continuam sem modelo | `scripts/plugins/hooks.py` + pontos de chamada mínimos em `agents.py`/`graph.py` |
| 4 | `feat/plugins-ui` | 1 | UI declarativa: blocos `form`, `table`, `list`, `text`, `button(action)`; ações Python registradas no plugin; renderizador React com MUI; plugin nunca injeta HTML/JS | `scripts/plugins/ui.py`, `frontend/src/features/plugins/declarative/` |
| 5 | `feat/plugins-triggers` | 1 | tipos de gatilho registrados por plugin, usando o motor de `trigger.py`/`custom_trigger.py`; limites padrão ajustáveis; criado **sempre desligado** | `scripts/plugins/triggers.py` |
| 6 | `feat/plugins-repo` | 1 | instalar por URL pública/privada (token configurado; acesso negado = "privado sem acesso"); job periódico `git fetch` → avalia o diff → **sempre pede aprovação**, nunca aplica sozinho | `scripts/plugins/repo.py` |
| 7 | `feat/plugins-polish` | 2–6 | `plugin.py init`, plugin de exemplo em `docs/examples/plugin-hello/`, testes de ponta a ponta, `docs/plugins.md` completo, linha no roadmap/README | docs e testes |

Fases 2–6 só começam depois que a 1 termina (partem da branch
`feat/plugins-core`), em paralelo, uma worktree cada. Para evitar conflito:
cada fase só edita os arquivos próprios acima; mudança em arquivo de outra
fase é o mínimo necessário e vai descrita na entrega. A 7 parte do resultado
das outras (merge das branches numa `feat/plugins-polish`).

## Critérios de pronto (toda fase)

- `pytest tests/test_plugins_*.py` e a suíte existente passam; `tests/test_encoding.py` passa.
- Frontend: `npm run build` e testes vitest passam (fases com UI).
- Nada escrito no cérebro real; nada de dado pessoal no repo.
- Entrega = resumo curto: o que fez, o que testou, lacunas, arquivos fora do escopo tocados.
