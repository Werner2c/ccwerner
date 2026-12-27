/**
 * Real Tauri/WebView2 check for saving global LangChain request settings.
 *
 * Start the compiled app with:
 *   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9229
 *
 * The script saves non-default values, reloads the page to prove persistence,
 * then restores the documented defaults.
 */
import { chromium } from "playwright-core";

const endpoint = process.argv[2] ?? "http://127.0.0.1:9229";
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

const openSettings = async () => {
  await page.locator(".app-shell").waitFor({ timeout: 30_000 });
  await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
  await page.getByRole("heading", { name: "设置", exact: true }).waitFor();
  const card = page.locator(".form-card").filter({ hasText: "流式内容块超时" });
  await card.waitFor();
  return card;
};

const save = async (card, chunkTimeout, timeout, retries, streamUsage) => {
  const numbers = card.locator('input[type="number"]');
  if ((await numbers.count()) !== 3) throw new Error("expected three numeric LangChain inputs");
  await numbers.nth(0).fill(String(chunkTimeout));
  await numbers.nth(1).fill(String(timeout));
  await numbers.nth(2).fill(String(retries));
  const checkbox = card.locator('input[type="checkbox"]');
  if (streamUsage) await checkbox.check();
  else await checkbox.uncheck();
  await card.getByRole("button", { name: "保存请求设置" }).click();
  await page
    .locator("[data-sonner-toast]")
    .filter({ hasText: "LangChain 请求设置已保存" })
    .waitFor();
};

let card = await openSettings();
await save(card, 450, 180, 3, true);

await page.reload({ waitUntil: "domcontentloaded" });
card = await openSettings();
const numbers = card.locator('input[type="number"]');
const persisted = await Promise.all([
  numbers.nth(0).inputValue(),
  numbers.nth(1).inputValue(),
  numbers.nth(2).inputValue(),
  card.locator('input[type="checkbox"]').isChecked(),
]);
if (
  persisted[0] !== "450" ||
  persisted[1] !== "180" ||
  persisted[2] !== "3" ||
  persisted[3] !== true
) {
  throw new Error(`LangChain settings did not persist after reload: ${JSON.stringify(persisted)}`);
}
console.log("LangChain settings persisted after app reload");

await save(card, 300, 120, 2, false);
await page.reload({ waitUntil: "domcontentloaded" });
card = await openSettings();
const restored = await Promise.all([
  card.locator('input[type="number"]').nth(0).inputValue(),
  card.locator('input[type="number"]').nth(1).inputValue(),
  card.locator('input[type="number"]').nth(2).inputValue(),
  card.locator('input[type="checkbox"]').isChecked(),
]);
if (
  restored[0] !== "300" ||
  restored[1] !== "120" ||
  restored[2] !== "2" ||
  restored[3] !== false
) {
  throw new Error(`LangChain defaults were not restored: ${JSON.stringify(restored)}`);
}

if (errors.length > 0) {
  console.error(errors.join("\n"));
  process.exitCode = 1;
} else {
  console.log("Tauri LangChain settings E2E passed");
}
await browser.close();
