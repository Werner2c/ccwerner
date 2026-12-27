/**
 * Browser-only visual smoke test for the CCWerner UI.
 * Usage: node scripts/visual-check.mjs [baseUrl]
 * Requires the Vite dev server and a local Edge/Chrome install.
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

async function shot(name) {
  // Let the drawer's 380ms spring settle before capturing.
  await page.waitForTimeout(560);
  await page.screenshot({ path: path.join(outDir, `${name}.png`), fullPage: false });
  console.log(`screenshot ${name}`);
}

async function waitForToastsToClear() {
  await page
    .locator("[data-sonner-toast]")
    .waitFor({ state: "detached", timeout: 6500 })
    .catch(() => undefined);
}

await page.goto(baseUrl, { waitUntil: "networkidle" });
await page.locator(".app-shell").waitFor();
await page.getByText("发布前检查清单").first().waitFor();
await shot("01-chat-light");

// Welcome state
await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();
await shot("02-welcome-light");

// Ask-user flow -> question sheet
await page.locator(".composer-input").fill("问我一个问题");
await page.locator(".composer-input").press("Enter");
await page.getByText("CCWerner 想问你").waitFor();
await shot("02b-question-light");
await page.locator(".question-option").first().click();
await page.getByRole("button", { name: "发送回答" }).click();
await page.waitForFunction(
  () => !document.querySelector(".working-pill"),
  undefined,
  { timeout: 20_000 },
);
await shot("02c-question-answered-light");
await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();

// Trigger the demo write-note flow -> approval sheet
await page.getByRole("button", { name: /保存笔记/ }).click();
await page.getByRole("dialog").waitFor();
await page.getByText("允许「写入文件」吗？").waitFor();
await shot("03-approval-sheet-light");

// Allow once and let the demo run finish
await page.getByRole("button", { name: "仅本次允许" }).click();
await page.getByText("workspace-notes__create_note").first().waitFor();
await page.getByRole("button", { name: "发送消息" }).waitFor();
await page.waitForFunction(
  () => !document.querySelector(".working-pill"),
  undefined,
  { timeout: 20_000 },
);
await shot("04-chat-completed-light");

// Skills gallery
await page.locator(".sidebar-nav").getByRole("button", { name: "技能", exact: true }).click();
await page.getByRole("heading", { name: "技能", exact: true }).waitFor();
await page.locator(".extension-card").first().waitFor();
await shot("05-skills-light");

// AstrBot-style batch skill upload (browser demo bridge)
await page.getByRole("button", { name: "上传技能", exact: true }).click();
await page.getByRole("dialog").waitFor();
await page.locator(".skill-upload-dropzone").waitFor();
await page.locator('input[type="file"]').setInputFiles([
  {
    name: "ModelScope-free-image_gen.zip",
    mimeType: "application/zip",
    buffer: Buffer.from("PK\u0003\u0004demo-one"),
  },
  {
    name: "team-checklist.zip",
    mimeType: "application/zip",
    buffer: Buffer.from("PK\u0003\u0004demo-two"),
  },
]);
await page.getByRole("button", { name: /开始安装（2）/ }).waitFor({ timeout: 10_000 });
await shot("06-skill-upload-light");
await page.getByRole("button", { name: /开始安装（2）/ }).click();
await page.locator(".skill-upload-status.is-installed").nth(1).waitFor({ timeout: 15_000 });
await shot("07-skill-upload-result-light");
await page.getByRole("button", { name: "完成", exact: true }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await waitForToastsToClear();

// Local skill file tree editor
await page.locator(".extension-card", { hasText: "ModelScope-free-image_gen" }).waitFor();
await page.locator(".extension-card", { hasText: "ModelScope-free-image_gen" }).click();
await page.getByRole("dialog").waitFor();
await page.locator(".skill-editor-textarea").waitFor();
await shot("08-skill-editor-light");
const editor = page.locator(".skill-editor-textarea");
await editor.fill(`${await editor.inputValue()}\n\n<!-- visual check -->\n`);
await page.getByRole("button", { name: "保存", exact: true }).click();
await page.getByText("技能文件已保存", { exact: false }).first().waitFor();
await shot("09-skill-editor-saved-light");
await page.keyboard.press("Escape");
await page.getByRole("dialog").waitFor({ state: "detached" });

// Plugin-provided skill is visible and read-only on the Skills page.
await page
  .locator(".extension-card", { hasText: "Workspace Notes" })
  .getByRole("button", { name: "查看", exact: true })
  .click();
await page.getByRole("dialog").waitFor();
await page.getByText("这个技能由插件提供", { exact: false }).first().waitFor();
await shot("10-skill-editor-readonly-light");
await page.keyboard.press("Escape");
await page.getByRole("dialog").waitFor({ state: "detached" });

// Plugins gallery and plugin detail
await page.locator(".sidebar-nav").getByRole("button", { name: "插件", exact: true }).click();
await page.getByRole("heading", { name: "插件", exact: true }).waitFor();
await page.locator(".extension-card").first().waitFor();
await shot("11-plugins-light");
await page.locator(".extension-card", { hasText: "Workspace Notes" }).click();
await page.getByRole("dialog").waitFor();
await page.getByRole("dialog").getByText("已验证", { exact: false }).first().waitFor();
await shot("12-plugin-detail-light");
await page.getByRole("button", { name: "关闭" }).click();
await page.getByRole("dialog").waitFor({ state: "detached" }).catch(() => {});

// Plugin install flow from the mock bridge
await page.locator('input[type="file"]').setInputFiles({
  name: "workspace-notes-1.0.0.ccwplugin.zip",
  mimeType: "application/zip",
  buffer: Buffer.from("PK\u0003\u0004demo"),
});
await page.getByText("Research Brief · research-brief@1.0.0").waitFor();
await shot("13-plugin-install-confirm-light");
const checks = page.locator(".consent-check");
for (let i = 0; i < (await checks.count()); i += 1) {
  await checks.nth(i).click();
}
await page.getByRole("button", { name: "安装并测试" }).click();
await page.getByText("测试通过", { exact: true }).first().waitFor({ timeout: 15_000 });
await shot("14-plugin-install-result-light");
await page.getByRole("button", { name: "完成" }).click();
await waitForToastsToClear();

// Runs
await page.locator(".sidebar-nav").getByRole("button", { name: /运行记录/ }).click();
await page.getByRole("heading", { name: "运行记录", exact: true }).waitFor();
await shot("15-runs-light");
await page.locator(".run-row").first().click();
await page.getByRole("dialog").waitFor();
await shot("16-run-detail-light");
await page.getByRole("button", { name: "关闭" }).click();
await page.getByRole("dialog").waitFor({ state: "detached" }).catch(() => {});

// Settings + dark mode
await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
await page.getByRole("heading", { name: "设置", exact: true }).waitFor();
await shot("17-settings-light");
await page.getByRole("tab", { name: "深色" }).click();
await shot("18-settings-dark");

// Dark welcome + approval
await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();
await shot("19-welcome-dark");
await page.getByRole("button", { name: /运行命令/ }).click();
await page.getByRole("dialog").waitFor();
await page.getByText("允许「执行命令」吗？").waitFor();
await shot("20-approval-high-risk-dark");
await page.getByRole("button", { name: "拒绝" }).click();
await page.waitForFunction(
  () => !document.querySelector(".working-pill"),
  undefined,
  { timeout: 20_000 },
);

await page.locator(".sidebar-nav").getByRole("button", { name: "技能", exact: true }).click();
await page.getByRole("heading", { name: "技能", exact: true }).waitFor();
await shot("21-skills-dark");

// Back to light for final state
await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
await page.getByRole("tab", { name: "浅色" }).click();

await browser.close();
if (errors.length > 0) {
  console.error("Browser errors:\n" + errors.join("\n"));
  process.exitCode = 1;
} else {
  console.log("visual check passed");
}
