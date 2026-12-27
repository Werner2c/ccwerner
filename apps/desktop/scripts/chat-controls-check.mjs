/**
 * Browser-only check for inserting messages while busy and terminating a run.
 * Usage: node scripts/chat-controls-check.mjs [baseUrl]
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

async function waitUntilIdle() {
  await page.waitForFunction(
    () =>
      !document.querySelector(".working-pill") &&
      !document.querySelector(".message-queued"),
    undefined,
    { timeout: 30_000 },
  );
}

await page.goto(baseUrl, { waitUntil: "networkidle" });
await page.locator(".app-shell").waitFor();
await page.getByText("发布前检查清单").first().waitFor();

// 1. Composer stays editable while a run is active, and the run can be terminated.
await page.getByRole("button", { name: "新对话" }).click();
await page.locator(".composer-input").fill("测试终止当前生成");
await page.locator(".composer-input").press("Enter");
await page.locator(".working-pill").waitFor();
await page.waitForFunction(
  () => !document.querySelector(".composer-input")?.disabled,
);
if (await page.locator(".composer-input").isDisabled()) {
  throw new Error("composer input must stay editable while a run is active");
}
await page.locator(".composer-input").fill("输入框仍然可以输入");
if ((await page.locator(".composer-input").inputValue()) !== "输入框仍然可以输入") {
  throw new Error("composer input value was not accepted while busy");
}
await page.getByRole("button", { name: "终止对话" }).click();
await page.locator(".run-cancelled-card").waitFor({ timeout: 10_000 });
await waitUntilIdle();
if ((await page.getByRole("button", { name: "终止对话" }).count()) !== 0) {
  throw new Error("stop button should disappear after the run is cancelled");
}

// 2. Sending while busy inserts a visible queued message and auto-sends it after the run.
await page.getByRole("button", { name: "新对话" }).click();
await page.locator(".composer-input").fill("第一轮消息");
await page.locator(".composer-input").press("Enter");
await page.locator(".working-pill").waitFor();
await page.locator(".composer-input").fill("插入的第二条");
await page.getByRole("button", { name: "插入消息" }).click();
await page.locator(".message-queued").getByText("插入的第二条").waitFor();
await page.waitForTimeout(300);
await page.screenshot({ path: path.join(outDir, "22-chat-insert-busy-light.png") });
console.log("screenshot 22-chat-insert-busy-light");
if ((await page.locator(".composer-input").inputValue()) !== "") {
  throw new Error("composer should clear after inserting a queued message");
}
await page.waitForFunction(
  () =>
    !document.querySelector(".working-pill") &&
    !document.querySelector(".message-queued") &&
    [...document.querySelectorAll(".assistant-message")].some((node) =>
      (node.textContent ?? "").includes("插入的第二条"),
    ),
  undefined,
  { timeout: 30_000 },
);
const assistantText = await page.locator(".assistant-message").last().innerText();
if (!assistantText.includes("插入的第二条")) {
  throw new Error("the queued message was not answered after the first run finished");
}

// 3. Inserting and then stopping immediately still delivers the inserted message.
await page.getByRole("button", { name: "新对话" }).click();
await page.locator(".composer-input").fill("会被终止的消息");
await page.locator(".composer-input").press("Enter");
await page.locator(".working-pill").waitFor();
await page.locator(".composer-input").fill("终止后继续发送");
await page.getByRole("button", { name: "插入消息" }).click();
await page.locator(".message-queued").getByText("终止后继续发送").waitFor();
await page.getByRole("button", { name: "终止对话" }).click();
await page.waitForFunction(
  () =>
    !document.querySelector(".working-pill") &&
    !document.querySelector(".message-queued") &&
    [...document.querySelectorAll(".assistant-message")].some((node) =>
      (node.textContent ?? "").includes("终止后继续发送"),
    ),
  undefined,
  { timeout: 30_000 },
);
const afterStopText = await page.locator(".assistant-message").last().innerText();
if (!afterStopText.includes("终止后继续发送")) {
  throw new Error("the inserted message should run after terminating the current run");
}

if (errors.length > 0) {
  throw new Error(errors.join("\n"));
}
console.log("chat controls check passed");
await browser.close();
