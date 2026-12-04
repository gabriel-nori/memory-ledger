/**
 * The MUI theme the declarative renderer paints with: dark by default, the
 * palette of the UI rules (pink, black, blue, yellow), tuned to the app's own
 * tokens so a plugin page sits beside the rest of the brain without a seam.
 * Scoped to the renderer (no CssBaseline), so it never restyles the app.
 */
import { createTheme } from "@mui/material/styles";

export const pluginTheme = createTheme({
  palette: {
    mode: "dark",
    primary: { main: "#2997ff", contrastText: "#ffffff" },
    secondary: { main: "#ff5fa2", contrastText: "#111113" },
    warning: { main: "#ffd60a", contrastText: "#111113" },
    error: { main: "#ff6961" },
    success: { main: "#32d74b" },
    info: { main: "#64d2ff" },
    background: { default: "#111113", paper: "#1c1c1e" },
    text: { primary: "#f5f5f7", secondary: "#98989f" },
    divider: "#ffffff1a",
  },
  shape: { borderRadius: 10 },
  typography: {
    fontFamily:
      '-apple-system, BlinkMacSystemFont, "SF Pro Text", ui-sans-serif, system-ui, "Segoe UI", Roboto, sans-serif',
    fontSize: 13,
    button: { textTransform: "none", fontWeight: 600 },
  },
  components: {
    // Thumb-sized targets on a phone; desktop only gets more room around them.
    MuiButton: { defaultProps: { disableElevation: true }, styleOverrides: { root: { minHeight: 40 } } },
    MuiTextField: { defaultProps: { size: "small", fullWidth: true } },
  },
});
