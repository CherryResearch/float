import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { preview } from "vite";
import { getChatWindowWidthBounds } from "../frontend/src/utils/chatWindowSizing.js";
import { setChromiumViewport, withChromiumPage } from "./capture_ui_chromium.mjs";

const frontendRoot = fileURLToPath(new URL("../frontend/", import.meta.url));
const serverModel = "example/grok-long-server-model-name-for-layout-checks";
const serverUrl = "https://example.invalid/long/server/endpoint";
const apiResponses = {
  "/api/health": { status: "healthy" },
  "/api/settings": { mode: "server", server_url: serverUrl, transformer_model: serverModel },
  "/api/user-settings": { approval_level: "all", theme: "light" },
  "/api/themes": { themes: [] },
  "/api/llm/server/models": { models: [serverModel], reachable: true },
  "/api/models/registered": { models: [] },
  "/api/conversations": { conversations: [] },
};

const localApiFixture = {
  name: "topbar-layout-api-fixture",
  configurePreviewServer({ middlewares }) {
    middlewares.use("/api", (request, response) => {
      const pathname = new URL(request.url, "http://127.0.0.1").pathname;
      const body = request.method === "GET" ? apiResponses[`/api${pathname}`] : { status: "saved" };
      response.setHeader("Content-Type", "application/json");
      response.end(JSON.stringify(body ?? {}));
    });
  },
};

const findChromium = () => {
  const windowsBrowsers = [
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  ];
  const pathBrowsers = ["google-chrome", "chromium", "chromium-browser"];
  const candidates = process.platform === "win32"
    ? windowsBrowsers
    : pathBrowsers.map((command) => spawnSync("which", [command], { encoding: "utf8" }).stdout?.trim());
  const browserPath = [process.env.CHROME_PATH, ...candidates].find((candidate) =>
    candidate && existsSync(candidate));
  assert(browserPath, "Set CHROME_PATH to a Chrome, Chromium, or Edge executable.");
  return browserPath;
};

const evaluate = async (cdp, expression) => {
  const { result, exceptionDetails } = await cdp.send("Runtime.evaluate", {
    expression, awaitPromise: true, returnByValue: true,
  });
  if (exceptionDetails) {
    throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
  }
  return result.value;
};

// Runs inside Chromium against the rendered app and its actual styles.
const checkTopBar = async ({ controls, railWidth, viewport, modelWarning }) => {
  const check = (condition, message) => {
    if (!condition) throw new Error(message);
  };
  const waitFor = async (predicate, message) => {
    const deadline = Date.now() + 5000;
    while (!predicate()) {
      check(Date.now() < deadline, message);
      await new Promise((resolve) => setTimeout(resolve, 25));
    }
  };
  await waitFor(() => {
    const header = document.querySelector(".topbar-inner");
    if (!header || (railWidth && Math.abs(header.getBoundingClientRect().width - railWidth) > 2)) return false;
    return header.querySelector(controls === "inline"
      ? ".server-ip-input"
      : "[aria-label='Toggle inference controls']");
  }, `Server header did not render with ${controls} controls`);
  await document.fonts.ready;
  if (modelWarning) {
    await waitFor(() => document.querySelector(".runtime-model-warning") &&
      document.querySelector('[aria-label="Toggle inference controls"]')?.getAttribute("aria-expanded") === "true",
    "Model warning did not open the inference menu");
  }
  const rail = document.querySelector(".topbar-inner");
  const railRect = rail.getBoundingClientRect();
  check(window.innerWidth === viewport.width && window.innerHeight === viewport.height, "Unexpected Chromium viewport");
  check(![...rail.querySelectorAll("h1, a")].some((element) => element.textContent.trim().toLowerCase() === "float"), "Float wordmark is visible");
  const tabs = [...rail.querySelectorAll(".topbar-tabs [role=tab]")];
  check(tabs.map((tab) => tab.textContent.trim()).join(",") === "chat,knowledge,settings", "Missing navigation tabs");
  const midpoint = (rect) => ({ x: (rect.left + rect.right) / 2, y: (rect.top + rect.bottom) / 2 });
  const within = (inner, outer) => inner.left >= outer.left - 1 && inner.right <= outer.right + 1;
  const hitTest = (element, rect, label) => {
    check(rect.width > 0 && rect.height > 0, `${label} has no visible size`);
    const { x, y } = midpoint(rect);
    const target = document.elementFromPoint(x, y);
    check(element.contains(target), `${label} is covered by ${target?.tagName} ${target?.getAttribute("class") || ""} at (${x}, ${y})`);
  };
  const tabRects = tabs.map((tab) => tab.getBoundingClientRect());
  const tabGroup = { left: tabRects[0].left, right: tabRects.at(-1).right };
  const centerOffset = Math.abs(midpoint(tabGroup).x - midpoint(railRect).x);
  const verticalOffset = Math.abs(midpoint(tabRects[0]).y - midpoint(railRect).y);
  check(centerOffset <= 2, "Navigation is off center");
  check(verticalOffset <= 2, `Navigation is ${verticalOffset}px off center vertically`);
  check(tabRects[0].width <= 64, `Chat tab is ${tabRects[0].width}px wide`);
  tabs.forEach((tab, index) => {
    const rect = tabRects[index];
    check(rect.height <= 36, `${tab.textContent} tab is ${rect.height}px tall`);
    const label = document.createRange();
    label.selectNodeContents(tab);
    const labelOffset = midpoint(label.getBoundingClientRect()).y - midpoint(railRect).y;
    check(Math.abs(labelOffset) <= 2, `${tab.textContent} label is ${labelOffset}px off center vertically`);
    check(within(rect, railRect), `Clipped tab: ${tab.textContent}`);
    hitTest(tab, rect, tab.textContent);
  });

  const actions = rail.querySelector(".topbar-actions");
  const actionRect = actions.getBoundingClientRect();
  check(tabGroup.right <= actionRect.left + 1, "Inference controls overlap the tabs");
  const menu = actions.querySelector('[aria-label="Toggle inference controls"]');
  if (controls === "inline") check(!menu, "Desktop inference controls should be inline");
  for (const action of actions.querySelectorAll("a, button, input, select")) {
    const rect = action.getBoundingClientRect();
    check(within(rect, actionRect), `Header control overlaps navigation or overflows: ${action.className}`);
    hitTest(action, rect, action.getAttribute("aria-label") || action.className);
  }

  let inferenceControls = actions;
  const menuInitiallyExpanded = menu?.getAttribute("aria-expanded") === "true";
  if (menu) {
    // Model feedback can open this menu before the check reaches it.
    if (!menuInitiallyExpanded) menu.click();
    await waitFor(() => {
      const currentMenu = document.querySelector('[aria-label="Toggle inference controls"]');
      const popover = document.querySelector(".topbar-compact-controls-popover");
      return currentMenu?.getAttribute("aria-expanded") === "true" &&
        popover?.getBoundingClientRect().width > 0 && popover.getBoundingClientRect().height > 0;
    }, `Inference menu did not expand (initially expanded: ${menuInitiallyExpanded})`);
    inferenceControls = document.querySelector(".topbar-compact-controls-popover");
    check(inferenceControls, "Expanded inference controls did not render");
  }
  const model = inferenceControls.querySelector(".model-select");
  const endpoint = inferenceControls.querySelector(".server-ip-input");
  check(model?.value && endpoint?.value, "Server case must render both inference fields");
  check(inferenceControls.querySelector('[aria-label="This model may not be trustworthy."]'), "Server case must render a trust warning");
  const controlsRect = inferenceControls.getBoundingClientRect();
  const runtime = inferenceControls.querySelector(".runtime-select");
  check(runtime, "Runtime selector is missing");
  for (const control of [endpoint, runtime, model]) {
    const rect = control.getBoundingClientRect();
    check(within(rect, controlsRect), `Clipped inference control: ${control.className}`);
    hitTest(control, rect, control.className);
  }

  const approval = actions.querySelector(".approval-chip") || inferenceControls.querySelector(".approval-chip");
  check(approval, "Approval cycle button is missing");
  const approvalRect = approval.getBoundingClientRect();
  check(approvalRect.width <= 32, `Approval button is ${approvalRect.width}px wide`);
  check(within(approvalRect, actions.contains(approval) ? railRect : controlsRect), "Approval button is clipped");
  hitTest(approval, approvalRect, "Approval button");
  for (const label of ["Review all", "High risk only", "Full auto"]) {
    await waitFor(() => approval.getAttribute("aria-label") === `Approval mode: ${label}`, `Missing approval mode: ${label}`);
    approval.click();
  }
  await waitFor(() => approval.getAttribute("aria-label") === "Approval mode: Review all", "Approval cycle did not return to Review all");
  return {
    settingsPoint: midpoint(tabRects.at(-1)),
    railWidth: Math.round(railRect.width),
    centerOffset: Number(centerOffset.toFixed(2)),
    verticalOffset: Number(verticalOffset.toFixed(2)),
    tabWidths: tabRects.map((rect) => Math.round(rect.width)),
    approvalWidth: approvalRect.width,
    menuInitiallyExpanded,
  };
};

const browserPath = findChromium();
const app = await preview({
  configFile: false,
  root: frontendRoot,
  plugins: [localApiFixture],
  preview: { host: "127.0.0.1", port: 0 },
});
try {
  const targetUrl = `http://127.0.0.1:${app.httpServer.address().port}/`;
  const desktop = { width: 1920, height: 1080 };
  const resizedRail = getChatWindowWidthBounds(desktop.width).minWidth;
  const screenshotDir = process.env.FLOAT_TOPBAR_SCREENSHOTS;
  const cases = [
    { label: "1920×1080 desktop", viewport: desktop, controls: "inline", screenshot: "topbar-desktop.png" },
    { label: "1920×1080 narrow rail", viewport: desktop, railWidth: 1004, controls: "menu", screenshot: "topbar-narrow-rail.png" },
    { label: "1920×1080 resized rail", viewport: desktop, railWidth: resizedRail, controls: "menu" },
    { label: "1920×1080 resized rail with model warning", viewport: desktop, railWidth: resizedRail, controls: "menu", modelWarning: true, screenshot: "topbar-warning-menu.png" },
    {
      label: "Pixel 9 portrait",
      viewport: {
        width: 412,
        height: 924,
        deviceScaleFactor: 2.625,
        mobileUserAgent: "Mozilla/5.0 (Linux; Android 14; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
      },
      controls: "menu",
      screenshot: "topbar-mobile.png",
    },
  ];
  const failures = [];
  await withChromiumPage({ browserPath, ...desktop }, async (cdp) => {
    await cdp.send("Emulation.setScrollbarsHidden", { hidden: false });
    const runCase = async (testCase) => {
      apiResponses["/api/llm/server/models"] = testCase.modelWarning
        ? { models: ["example/other-loaded-model"], loaded_model: "example/other-loaded-model", reachable: true }
        : { models: [serverModel], reachable: true };
      await setChromiumViewport(cdp, testCase.viewport);
      const preferences = {
        backendMode: "server",
        transformerModel: serverModel,
        serverUrl,
        ...(testCase.railWidth && { chatWindowWidth: String(testCase.railWidth) }),
      };
      const { identifier } = await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
        source: `localStorage.clear(); for (const [key, value] of Object.entries(${JSON.stringify(preferences)})) localStorage.setItem(key, value);`,
      });
      const loaded = cdp.waitForEvent("Page.loadEventFired");
      try {
        await cdp.send("Page.navigate", { url: targetUrl });
        await loaded;
      } finally {
        await cdp.send("Page.removeScriptToEvaluateOnNewDocument", { identifier });
      }
      let measurement;
      try {
        measurement = await evaluate(cdp, `(${checkTopBar})(${JSON.stringify(testCase)})`);
      } finally {
        if (screenshotDir && testCase.screenshot) {
          await mkdir(screenshotDir, { recursive: true });
          const { data } = await cdp.send("Page.captureScreenshot", { format: "png" });
          await writeFile(join(screenshotDir, testCase.screenshot), Buffer.from(data, "base64"));
        }
      }
      const { settingsPoint, ...metrics } = measurement;
      if (testCase.controls === "inline") {
        await cdp.send("Input.dispatchMouseEvent", { ...settingsPoint, type: "mousePressed", button: "left", clickCount: 1 });
        await cdp.send("Input.dispatchMouseEvent", { ...settingsPoint, type: "mouseReleased", button: "left", clickCount: 1 });
        assert.equal(await evaluate(cdp, "location.pathname"), "/settings");
      }
      console.log(`Passed top bar layout: ${testCase.label} ${JSON.stringify(metrics)}`);
    };
    for (const testCase of cases) {
      try {
        await runCase(testCase);
      } catch (error) {
        failures.push(new Error(`${testCase.label}: ${error.message}`, { cause: error }));
      }
    }
  });
  if (failures.length) throw new AggregateError(failures, "Chromium top bar layout checks failed");
} finally {
  await new Promise((resolve) => app.httpServer.close(resolve));
}
