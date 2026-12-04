/**
 * Renders a plugin's declarative pages with MUI, mobile-first.
 *
 * The plugin decides WHAT is on the page, never how it is drawn: the blocks
 * are a closed set (`text`, `form`, `table`, `list`, `button`), each drawn by
 * this app's components, every string as text. Actions run on the server
 * through the block that declares them (`role` + block id); this component
 * never names an action itself.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Card from "@mui/material/Card";
import CardContent from "@mui/material/CardContent";
import CircularProgress from "@mui/material/CircularProgress";
import Stack from "@mui/material/Stack";
import Tab from "@mui/material/Tab";
import Tabs from "@mui/material/Tabs";
import Typography from "@mui/material/Typography";
import { ThemeProvider } from "@mui/material/styles";
import { ButtonView, FormView, ListView, TableView, TextView } from "./blocks";
import { cleanPages, cleanResult } from "./schema";
import { pluginTheme } from "./theme";
import type { Block, Page, Role, Row, RunRequest, RunResult, Scalar } from "./types";

export type Runner = (req: RunRequest) => Promise<RunResult>;

interface BlockState {
  busy?: boolean;
  result?: RunResult;
  /** What a `source` / `values` action answered. */
  data?: RunResult;
}

function BlockCard({ block, children }: { block: Block; children: React.ReactNode }) {
  return (
    <Card variant="outlined" data-block={block.id ?? undefined} data-block-type={block.type}>
      <CardContent sx={{ p: { xs: 1.5, sm: 2 }, "&:last-child": { pb: { xs: 1.5, sm: 2 } } }}>
        {block.title && (
          <Typography variant="subtitle1" component="h3" sx={{ fontWeight: 600, mb: 1 }}>
            {block.title}
          </Typography>
        )}
        {children}
      </CardContent>
    </Card>
  );
}

export function DeclarativePage({ page, run }: { page: Page; run: Runner }) {
  const [state, setState] = useState<Record<string, BlockState>>({});
  const patch = (id: string, p: BlockState) => setState((s) => ({ ...s, [id]: { ...s[id], ...p } }));

  const call = useCallback(
    async (block: Block, role: Role, extra: Partial<RunRequest> = {}) => {
      const id = block.id as string;
      patch(id, { busy: true, ...(role === "source" || role === "values" ? {} : { result: undefined }) });
      let res: RunResult;
      try {
        res = cleanResult(await run({ page: page.id, block: id, role, ...extra }));
      } catch (err) {
        res = { ok: false, error: err instanceof Error ? err.message : String(err) };
      }
      if (role === "source" || role === "values") patch(id, { busy: false, data: res });
      else patch(id, { busy: false, result: res });
      return res;
    },
    [page.id, run],
  );

  const loadSources = useCallback(() => {
    for (const b of page.blocks) {
      if (!b.id || b.available === false) continue;
      if ("source" in b && b.source) void call(b, "source");
      if (b.type === "form" && b.values) void call(b, "values");
    }
  }, [page.blocks, call]);

  useEffect(() => {
    setState({});
    loadSources();
  }, [loadSources]);

  const act = async (block: Block, role: Role, extra: Partial<RunRequest> = {}) => {
    const res = await call(block, role, extra);
    if (res.ok && res.refresh) loadSources();
  };

  return (
    <Stack spacing={{ xs: 1.5, sm: 2 }}>
      {page.description && (
        <Typography variant="body2" color="text.secondary">
          {page.description}
        </Typography>
      )}
      {page.blocks.map((b, i) => {
        const st = (b.id && state[b.id]) || {};
        const off = b.available === false || !!st.busy;
        const data = st.data;
        let body: React.ReactNode;
        switch (b.type) {
          case "text":
            body = <TextView block={b} text={data?.text ?? data?.message ?? b.text} />;
            break;
          case "form":
            body = (
              <FormView
                block={b}
                given={data?.values}
                disabled={off}
                onSubmit={(values: Record<string, Scalar>) => act(b, "submit", { values })}
              />
            );
            break;
          case "table":
            body = (
              <TableView block={b} rows={data?.rows ?? b.rows} disabled={off} onRow={(row: Row) => act(b, "row", { row })} />
            );
            break;
          case "list":
            body = <ListView block={b} items={data?.items ?? b.items} />;
            break;
          case "button":
            body = <ButtonView block={b} disabled={off} onClick={() => act(b, "click")} />;
            break;
        }
        return (
          <BlockCard key={b.id ?? `b${i}`} block={b}>
            {body}
            {st.busy && <CircularProgress size={16} sx={{ mt: 1 }} aria-label="running" />}
            {b.available === false && (
              <Alert severity="info" sx={{ mt: 1 }}>
                Unavailable: {b.unavailable || "the plugin cannot run this"}
              </Alert>
            )}
            {data && !data.ok && (
              <Alert severity="error" sx={{ mt: 1 }}>
                {data.error || "failed"}
              </Alert>
            )}
            {st.result && (st.result.message || !st.result.ok) && (
              <Alert severity={st.result.ok ? "success" : "error"} sx={{ mt: 1 }} role="status">
                {st.result.ok ? st.result.message : st.result.error || "failed"}
              </Alert>
            )}
          </BlockCard>
        );
      })}
    </Stack>
  );
}

/**
 * Every page of a plugin, as tabs when there is more than one. `pages` may be
 * the raw payload: it goes through the renderer's own schema guard first.
 */
export function DeclarativeRenderer({ pages, run }: { pages: unknown; run: Runner }) {
  const clean = useMemo(() => cleanPages(pages), [pages]);
  const [tab, setTab] = useState(0);
  const current = clean[Math.min(tab, clean.length - 1)];
  return (
    <ThemeProvider theme={pluginTheme}>
      <Box sx={{ width: "100%", maxWidth: 880, mx: "auto", color: "text.primary" }}>
        {clean.length > 1 && (
          <Tabs
            value={Math.min(tab, clean.length - 1)}
            onChange={(_e, v: number) => setTab(v)}
            variant="scrollable"
            scrollButtons="auto"
            sx={{ mb: 2 }}
          >
            {clean.map((p) => (
              <Tab key={p.id} label={p.title} />
            ))}
          </Tabs>
        )}
        {current ? (
          <DeclarativePage key={current.id} page={current} run={run} />
        ) : (
          <Typography variant="body2" color="text.secondary">
            This plugin declares no page.
          </Typography>
        )}
      </Box>
    </ThemeProvider>
  );
}
