/**
 * One plugin's declarative UI, fetched from the server. Meant to be mounted by
 * the plugin management screen (phase 2) or a route of its own:
 *
 *     <PluginUIPage pluginId="slack-digest" />
 */
import { useCallback } from "react";
import Alert from "@mui/material/Alert";
import Stack from "@mui/material/Stack";
import Typography from "@mui/material/Typography";
import { ThemeProvider } from "@mui/material/styles";
import { Spinner, StatusMessage } from "@/components";
import { useAsync } from "@/hooks/useAsync";
import { pluginUiApi } from "./api";
import { DeclarativeRenderer } from "./DeclarativeRenderer";
import { pluginTheme } from "./theme";
import type { PluginUIPayload, RunRequest } from "./types";

export function PluginUIPage({ pluginId }: { pluginId: string }) {
  const res = useAsync<PluginUIPayload>((signal) => pluginUiApi.pages(pluginId, signal), [pluginId]);
  const run = useCallback((req: RunRequest) => pluginUiApi.run(pluginId, req), [pluginId]);

  if (res.loading && !res.data) return <Spinner label="reading the plugin's page" />;
  if (res.error) return <StatusMessage tone="error">{res.error}</StatusMessage>;
  if (!res.data) return null;
  const { plugin, pages, errors } = res.data;
  return (
    <ThemeProvider theme={pluginTheme}>
      <Stack spacing={2} sx={{ color: "text.primary" }}>
        <Typography variant="h6" component="h2">
          {plugin.name}
        </Typography>
        {!plugin.loaded && (
          <Alert severity="info">
            The plugin is not loaded ({plugin.status || "unknown"}): its page shows, its actions do not run.
          </Alert>
        )}
        {errors.length > 0 && (
          <Alert severity="warning">
            {errors.length === 1 ? "A page was" : `${errors.length} pages were`} left out because it breaks the
            schema: {errors.join("; ")}
          </Alert>
        )}
        <DeclarativeRenderer pages={pages} run={run} />
      </Stack>
    </ThemeProvider>
  );
}
