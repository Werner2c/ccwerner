/**
 * Browser demo smoke test for v1.3 controls: model/reasoning menu,
 * permission modes, attachments, provider sheet and log deletion.
 * Run with the Vite dev server on http://127.0.0.1:1420/.
 */
import { chromium } from "playwright-core";
import { mkdir } from "node:fs/promises";
import path from "node:path";

const baseUrl = process.argv[2] ?? "http://127.0.0.1:1420/";
const outDir = path.resolve("artifacts", "screenshots");
await mkdir(outDir, { recursive: true });
const executablePath =
  process.env.CCWERNER_BROWSER ??
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
const browser = await chromium.launch({
  executablePath,
  headless: true,
  args: ["--force-device-scale-factor=1"],
});
const context = await browser.newContext({
  viewport: { width: 1320, height: 860 },
  locale: "zh-CN",
  colorScheme: "light",
});
const page = await context.newPage();
const errors = [];
page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
page.on("console", (message) => {
  if (message.type() === "error") errors.push(`console: ${message.text()}`);
});
const shot = async (name) => {
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(outDir, `${name}.png`) });
  console.log(`screenshot ${name}`);
};

await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
await page.locator(".app-shell").waitFor();
await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();

// Model + reasoning menu
await page.locator(".composer-model-pill").click();
await page.locator(".menu-popup").waitFor();
await shot("v13-model-menu-light");
await page.getByRole("menuitemradio", { name: "高", exact: true }).click();
await page.waitForTimeout(150);

// Permission menu and full-access warning
await page.locator(".composer-pill").filter({ hasText: "工作区内修改" }).click();
await page.locator(".menu-popup").waitFor();
await shot("v13-permission-menu-light");
await page.getByRole("menuitemradio", { name: /完全权限/ }).click();
await page.locator(".full-access-warning").waitFor();
await shot("v13-full-access-warning-light");
await page.locator(".composer-pill").filter({ hasText: "完全权限" }).click();
await page.getByRole("menuitemradio", { name: /工作区内修改/ }).click();

// Attachment picker + attachment-only message via the browser mock bridge
const fileChooserPromise = page.waitForEvent("filechooser");
await page.locator('button[aria-label="添加附件"]').click();
const chooser = await fileChooserPromise;
await chooser.setFiles({
  name: "notes.md",
  mimeType: "text/markdown",
  buffer: Buffer.from("# 附件标题\n\n这是上传的 Markdown 内容。", "utf8"),
});
await page.locator(".composer .attachment-chip").waitFor();
await shot("v13-attachment-chip-light");
await page.locator(".composer-send").click();
await page.locator(".working-pill").waitFor({ timeout: 5000 });
await page.waitForFunction(
  () => !document.querySelector(".working-pill"),
  undefined,
  { timeout: 20_000 },
);
await shot("v13-attachment-answer-light");

// Settings provider sheet
await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
await page.getByRole("button", { name: "添加模型提供商" }).click();
await page.getByRole("dialog").waitFor();
await page.getByLabel("名称").fill("测试提供商");
await shot("v13-provider-sheet-light");
await page.getByRole("button", { name: "关闭" }).click();
await page.getByRole("dialog").waitFor({ state: "detached" }).catch(() => undefined);

// Runs page delete flow (cancel to preserve demo data)
await page.locator(".sidebar-nav").getByRole("button", { name: "运行记录" }).click();
await page.getByRole("heading", { name: "运行记录", exact: true }).waitFor();
const firstRunWrap = page.locator(".run-row-wrap").first();
await firstRunWrap.hover();
await firstRunWrap.locator(".run-delete").click();
await page.getByRole("dialog").waitFor();
await shot("v13-run-delete-confirm-light");
await page.getByRole("button", { name: "取消" }).click();

if (errors.length > 0) {
  console.error(errors.join("\n"));
  process.exitCode = 1;
} else {
  console.log("v1.3 UI smoke passed");
}
await browser.close();
