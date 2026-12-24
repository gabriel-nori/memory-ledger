import { useNavigate } from "react-router-dom";
import { Section } from "@/features/shell/Section";
import { Badge, Card, CardHeader, EmptyState, Spinner, StatusMessage } from "@/components";
import { usePolling } from "@/hooks/usePolling";
import { pluralize } from "@/lib/format";
import { useState } from "react";
import { Button } from "@/components";
import { pluginsApi } from "./api";
import { InstallPlugin } from "./InstallPlugin";
import { RISK_TONE, STATUS_TONE } from "./risk";
import type { PermissionRow, PluginList } from "./types";
import "./plugins.css";

export { RISK_TONE, STATUS_TONE } from "./risk";

function counts(rows: PermissionRow[]) {
  const c = { allow_always: 0, block_always: 0, undecided: 0 };
  for (const r of rows) c[r.state] += 1;
  return c;
}

/** Plugins run in the brain's own process: what the gate can and cannot stop. */
export function SandboxNote() {
  return (
    <p className="ml-plugins__hint">
      Permissions govern what a plugin does through the brain&rsquo;s API (<code>ctx</code>). They are not a
      sandbox: a plugin runs in the brain&rsquo;s own Python process, and one that imports <code>socket</code> or{" "}
      <code>subprocess</code> directly goes around them. The evaluation report lists every such use it could see
      at install time.
    </p>
  );
}

/**
 * Every installed brain plugin, at a glance: on or off, how risky the install
 * evaluation found it, and where its permissions stand. Open one to manage it.
 * "Install plugin" opens the three-step flow: source, evaluation, approval.
 */
export function PluginsSection() {
  const navigate = useNavigate();
  const [installing, setInstalling] = useState(false);
  const list = usePolling<PluginList>((signal) => pluginsApi.list(signal), { intervalMs: 10_000 });

  return (
    <Section
      title="Plugins"
      lead={
        <>
          Code you installed into the brain, each with the permissions its manifest declares. A permission nobody
          decided yet opens a popup the first time a plugin asks for it.
        </>
      }
    >
      <div className="ml-plugins__counts">
        <Button variant="primary" onClick={() => setInstalling(true)}>
          Install plugin
        </Button>
      </div>
      {installing ? (
        <InstallPlugin onClose={() => setInstalling(false)} onInstalled={() => list.refresh?.()} />
      ) : null}
      <SandboxNote />
      {list.data?.plugins_off ? (
        <StatusMessage tone="info">
          Plugins are off on this server (<code>--no-plugins</code> or <code>SECOND_BRAIN_NO_PLUGINS=1</code>):
          nothing is loaded. You can still manage them here.
        </StatusMessage>
      ) : null}
      {list.error && !list.data ? <StatusMessage tone="error">{list.error}</StatusMessage> : null}
      {!list.data && !list.error ? <Spinner label="reading plugins" /> : null}
      {list.data && list.data.plugins.length === 0 ? (
        <EmptyState
          title="No plugins installed"
          hint={
            <>
              Use &ldquo;Install plugin&rdquo; to add one from a git repository, a zip URL or an uploaded zip. You read
              its evaluation before anything is installed.
            </>
          }
        />
      ) : null}
      {list.data?.plugins.map((p) => {
        const c = counts(p.permissions);
        const open = () => navigate(`/plugins/${encodeURIComponent(p.id)}`);
        return (
          <Card
            key={p.id}
            interactive
            role="link"
            tabIndex={0}
            aria-label={`open ${p.name ?? p.id}`}
            onClick={open}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                open();
              }
            }}
          >
            <CardHeader>
              <span className="ml-plugins__card-title">{p.name ?? p.id}</span>
              <span className="ml-plugins__muted">
                {p.id}
                {p.version ? ` · ${p.version}` : ""}
              </span>
              <span className="ml-plugins__spacer" />
              {p.status ? <Badge tone={STATUS_TONE[p.status] ?? "neutral"}>{p.status}</Badge> : null}
              {p.risk ? <Badge tone={RISK_TONE[p.risk] ?? "neutral"}>risk {p.risk}</Badge> : null}
            </CardHeader>
            {p.description ? <p className="ml-plugins__hint">{p.description}</p> : null}
            {p.status === "failed" && p.error ? <StatusMessage tone="error">{p.error}</StatusMessage> : null}
            {p.manifest_error ? <StatusMessage tone="error">{p.manifest_error}</StatusMessage> : null}
            <div className="ml-plugins__counts">
              <span className="ml-plugins__muted">{pluralize(p.permissions.length, "permission")}:</span>
              {c.allow_always ? <Badge tone="success">{c.allow_always} allowed</Badge> : null}
              {c.block_always ? <Badge tone="danger">{c.block_always} blocked</Badge> : null}
              {c.undecided ? <Badge tone="neutral">{c.undecided} undecided</Badge> : null}
              {p.pending ? <Badge tone="warn">{p.pending} waiting</Badge> : null}
            </div>
          </Card>
        );
      })}
    </Section>
  );
}
