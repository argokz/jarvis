import { createApp } from "vue";
import App from "./App.vue";
import { humanize, toReport } from "./lib/errors";
import { errors, state } from "./lib/state";
import { applyTheme } from "./lib/tokens";
import "./style.css";

applyTheme(document.documentElement, state.theme); // до первого кадра: страница сразу в выбранной палитре
const scheme = typeof matchMedia === "undefined" ? null : matchMedia("(prefers-color-scheme: light)");
scheme?.addEventListener("change", (e) => {
  if (state.theme === "auto") applyTheme(document.documentElement, "auto", e.matches);
});

// Любой необработанный сбой: человеку — понятная полоса, в журнал ядра — подробности для разбора.
const crash = (where: string, err: unknown) => {
  state.error = `Сбой в приложении: ${humanize(err)} Подробности записаны в журнал.`;
  void errors.report(toReport(where, err));
};
window.addEventListener("error", (e) => crash("window", e.error ?? e.message));
window.addEventListener("unhandledrejection", (e) => crash("promise", e.reason));

const app = createApp(App);
app.config.errorHandler = (err, _vm, info) => crash(`vue:${info}`, err);
app.mount("#app");
