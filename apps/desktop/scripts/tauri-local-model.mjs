/**
 * Drive the compiled Tauri app against a live local OpenAI-compatible model.
 * Start the app with WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9229.
 */
import { chromium } from "playwright-core";
import { mkdir } from "node:fs/promises";
import path from "node:path";

const prompt =
  process.argv[2] ??
  "请必须调用 workspace-notes__outline_note 工具读取 model-test.md，然后用中文报告它返回的标题大纲。不要编造。";
const expectTool = process.argv[3] ?? "workspace-notes__outline_note";
const shotName = process.argv[4] ?? "tauri-local-model-outline";

const endpoint = "http://127.0.0.1:9229";
const outDir = path.resolve("artifacts", "screenshots");
await mkdir(outDir, { recursive: true });

const browser = await chromium.connectOverCDP(endpoint);
let page = null;
for (const context of browser.contexts()) {
  for (const candidate of context.pages()) {
    if (candidate.url().startsWith("http://tauri.localhost")) page = candidate;
  }
}
if (!page) throw new Error("CCWerner page not found over CDP");

const errors = [];
page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
page.on("console", (message) => {
  if (message.type() === "error") errors.push(`console: ${message.text()}`);
});

await page.locator(".app-shell").waitFor();
if (!(await page.locator(".chat-page").count())) {
  await page.getByRole("button", { name: "新对话" }).click();
  await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();
}
console.log("bridge status:", (await page.locator(".sidebar-status").innerText()).trim());
console.log("model label:", await page.locator(".chat-model").first().innerText());

await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();
await page.locator(".composer-input").fill(prompt);
await page.locator(".composer-input").press("Enter");

// Real model latency varies; local models can take a while for the first token.
// Plugin tools that need fs.write open the approval sheet mid-run, so approve
// those with "仅本次允许" while polling for completion.
const deadline = Date.now() + 600_000;
let approvals = 0;
while (Date.now() < deadline) {
  const done = await page.evaluate(
    () =>
      !document.querySelector(".working-pill") &&
      !!(
        document.querySelector(".assistant-message .markdown") ||
        document.querySelector(".run-error-card")
      ),
  );
  if (done) break;
  const approve = page.getByRole("button", { name: "仅本次允许", exact: true });
  if (await approve.isVisible().catch(() => false)) {
    approvals += 1;
    console.log("approving tool permission once");
    await approve.click();
  }
  await page.waitForTimeout(250);
}
if (Date.now() >= deadline) throw new Error("timed out waiting for model run");
await page.waitForTimeout(800);

const toolNames = await page.locator(".tool-card-name").allTextContents();
const errorsInRun = await page.locator(".run-error-card").allTextContents();
const answers = await page.locator(".assistant-message .markdown").allTextContents();
console.log("tool calls:", toolNames);
console.log("approvals:", approvals);
console.log("run errors:", errorsInRun);
console.log("assistant answer:\n" + answers.join("\n---\n"));
await page.screenshot({ path: path.join(outDir, `${shotName}.png`) });
console.log(`screenshot ${shotName}`);

if (errorsInRun.length > 0) throw new Error("model run failed");
if (expectTool && !toolNames.some((name) => name.includes(expectTool))) {
  throw new Error(`expected tool ${expectTool} was not called`);
}
if (errors.length > 0) console.warn("browser errors:\n" + errors.join("\n"));
await browser.close();
console.log("local model desktop test passed");
