/**
 * End-to-end check against the compiled Tauri app's real WebView and sidecar.
 * Start the app with WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9229.
 */
import { chromium } from "playwright-core";
import { mkdir, stat } from "node:fs/promises";
import path from "node:path";

const endpoint = process.argv[2] ?? "http://127.0.0.1:9229";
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

async function shot(name) {
  await page.waitForTimeout(450);
  await page.screenshot({ path: path.join(outDir, `${name}.png`) });
  console.log(`screenshot ${name}`);
}

await page.locator(".app-shell").waitFor();
const status = (await page.locator(".sidebar-status").innerText()).trim();
console.log("bridge status:", status);
if (!status.includes("已连接")) throw new Error(`desktop bridge not connected: ${status}`);

await page.locator(".sidebar-nav").getByRole("button", { name: "技能", exact: true }).click();
await page.getByRole("heading", { name: "技能", exact: true }).waitFor();
await page.locator(".extension-card").first().waitFor();
const names = await page.locator(".extension-name").allTextContents();
console.log("skills:", names);
for (const expected of ["skill_create", "Repo Conventions", "workspace-notes"]) {
  if (!names.includes(expected)) throw new Error(`skill missing in real app: ${expected}`);
}
await shot("tauri-real-skills");

// A plugin-provided skill opens the file editor in read-only mode.
await page.locator(".extension-card", { hasText: "workspace-notes" }).click();
await page.getByRole("dialog").waitFor();
const dialog = page.getByRole("dialog");
await dialog.getByText("只读", { exact: false }).first().waitFor();
await dialog.getByText("这个技能由插件提供", { exact: false }).first().waitFor();
await shot("tauri-real-skill-editor-readonly");
await page.keyboard.press("Escape");
await page.getByRole("dialog").waitFor({ state: "detached", timeout: 10_000 });

// A local skill opens the same editor with save controls; its detail sheet still
// owns enable/disable and uninstall.
await page
  .locator(".extension-card", { hasText: "Repo Conventions" })
  .getByRole("button", { name: "详情", exact: true })
  .click();
await page.getByRole("dialog").waitFor();
const localDialog = page.getByRole("dialog");
await localDialog.getByText("已验证", { exact: false }).first().waitFor();
await shot("tauri-real-skill-detail");

await localDialog.getByRole("button", { name: "禁用", exact: true }).click();
await localDialog
  .getByRole("button", { name: "启用此版本", exact: true })
  .waitFor({ timeout: 15_000 });
await shot("tauri-real-skill-disabled");

await localDialog.getByRole("button", { name: "启用此版本", exact: true }).click();
await localDialog
  .getByRole("button", { name: "禁用", exact: true })
  .waitFor({ timeout: 15_000 });
await shot("tauri-real-skill-reenabled");
await page.getByRole("button", { name: "关闭" }).click();
await page.getByRole("dialog").waitFor({ state: "detached", timeout: 10_000 });

await page.locator(".sidebar-nav").getByRole("button", { name: "插件", exact: true }).click();
await page.getByRole("heading", { name: "插件", exact: true }).waitFor();
await page.locator(".extension-card").first().waitFor();
await shot("tauri-real-plugins");

await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
await page.getByRole("heading", { name: "设置", exact: true }).waitFor();
await page.getByText("输出 8,192 tokens").first().waitFor();
await page.getByText("上下文 128,000 tokens").first().waitFor();
await shot("tauri-real-settings");

// The compiled binary's real size on disk is useful release evidence.
const exe = path.resolve("src-tauri", "target", "release", "ccwerner.exe");
const info = await stat(exe);
console.log(`ccwerner.exe ${(info.size / 1024 / 1024).toFixed(1)} MB`);
await browser.close();
console.log("tauri e2e passed");
