/**
 * Real Tauri/WebView2 E2E for v1.3 features.
 *
 * Start the compiled app with:
 *   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9229
 *
 * The script starts a deterministic OpenAI-compatible SSE server, adds it as a
 * temporary provider, then exercises provider test, model/reasoning menu,
 * reasoning display, session rename/persistence, run-log deletion, session
 * deletion and permission-mode switching. It removes its temporary provider.
 */
import { chromium } from "playwright-core";
import { mkdir } from "node:fs/promises";
import http from "node:http";
import path from "node:path";

const endpoint = process.argv[2] ?? "http://127.0.0.1:9229";
const outDir = path.resolve("artifacts", "screenshots");
await mkdir(outDir, { recursive: true });
const providerName = "E2E Mock Reasoning";
const modelName = "mock-reasoning";
const sessionTitle = "V13 E2E Session";
const chatRequests = [];

const mockServer = http.createServer((request, response) => {
  let body = "";
  request.on("data", (chunk) => {
    body += chunk;
  });
  request.on("end", () => {
    if (request.url?.endsWith("/models")) {
      const payload = JSON.stringify({
        object: "list",
        data: [
          {
            id: modelName,
            object: "model",
            architecture: { input_modalities: ["text"] },
          },
        ],
      });
      response.writeHead(200, {
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(payload),
      });
      response.end(payload);
      return;
    }
    if (request.url?.endsWith("/chat/completions")) {
      try {
        chatRequests.push(JSON.parse(body));
      } catch {
        chatRequests.push(null);
      }
      const chunks = [
        {
          id: "mock-chatcmpl",
          object: "chat.completion.chunk",
          created: 1,
          model: modelName,
          choices: [
            { index: 0, delta: { role: "assistant", content: "" }, finish_reason: null },
          ],
        },
        {
          id: "mock-chatcmpl",
          object: "chat.completion.chunk",
          created: 1,
          model: modelName,
          choices: [
            {
              index: 0,
              delta: { reasoning_content: "Deterministic reasoning from the mock SSE server." },
              finish_reason: null,
            },
          ],
        },
        {
          id: "mock-chatcmpl",
          object: "chat.completion.chunk",
          created: 1,
          model: modelName,
          choices: [
            { index: 0, delta: { content: "Mock answer from real sidecar." }, finish_reason: null },
          ],
        },
        {
          id: "mock-chatcmpl",
          object: "chat.completion.chunk",
          created: 1,
          model: modelName,
          choices: [{ index: 0, delta: {}, finish_reason: "stop" }],
        },
      ];
      const stream =
        chunks.map((chunk) => `data: ${JSON.stringify(chunk)}\n\n`).join("") +
        "data: [DONE]\n\n";
      response.writeHead(200, {
        "Content-Type": "text/event-stream",
        "Content-Length": Buffer.byteLength(stream),
      });
      response.end(stream);
      return;
    }
    response.writeHead(404);
    response.end("not found");
  });
});
await new Promise((resolve) => mockServer.listen(0, "127.0.0.1", resolve));
const port = mockServer.address().port;
const mockBaseUrl = `http://127.0.0.1:${port}/v1`;
console.log("mock provider:", mockBaseUrl);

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

const shot = async (name) => {
  await page.waitForTimeout(350);
  await page.screenshot({ path: path.join(outDir, `${name}.png`) });
  console.log(`screenshot ${name}`);
};
const toastGone = async () => {
  await page
    .locator("[data-sonner-toast]")
    .waitFor({ state: "detached", timeout: 6500 })
    .catch(() => undefined);
};

await page.locator(".app-shell").waitFor();
const status = (await page.locator(".sidebar-status").innerText()).trim();
console.log("bridge status:", status);
if (!status.includes("已连接")) throw new Error(`desktop bridge not connected: ${status}`);

await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
await page.getByRole("heading", { name: "设置", exact: true }).waitFor();
const providerNames = await page.locator(".provider-card h3").allTextContents();
console.log("providers:", providerNames);
if (!providerNames.includes("DeepSeek API")) {
  throw new Error("DeepSeek API provider missing after migration");
}
if (!providerNames.some((name) => name.includes("自定义"))) {
  throw new Error("legacy custom provider missing after migration");
}

// Add the deterministic provider through the real provider sheet.
await page.getByRole("button", { name: "添加模型提供商" }).click();
await page.getByRole("dialog").waitFor();
await page.getByPlaceholder("例如：本地 Qwen").fill(providerName);
await page.getByPlaceholder("https://api.deepseek.com/v1").fill(mockBaseUrl);
await page.getByPlaceholder("deepseek-chat").fill(modelName);
await page.getByPlaceholder("输入 API Key").fill("test-key");
await shot("v13-tauri-provider-sheet");
await page.getByRole("dialog").getByRole("button", { name: "保存" }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await page.locator(".provider-card", { hasText: providerName }).waitFor();
await toastGone();
await shot("v13-tauri-provider-added");

const mockCard = page.locator(".provider-card", { hasText: providerName });
await mockCard.getByRole("button", { name: "测试连接" }).click();
await page.getByText(/连接成功/).first().waitFor({ timeout: 15_000 });
console.log("provider connection test passed");
await toastGone();

// New chat, switch provider/model and reasoning effort.
await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();
await page.locator(".composer-model-pill").click();
await page.locator(".menu-popup").waitFor();
await page.getByRole("menuitemradio", { name: modelName, exact: true }).click();
await page.locator(".composer-model-pill").click();
await page.getByRole("menuitemradio", { name: "高", exact: true }).click();
await shot("v13-tauri-new-chat");

await page.locator(".composer-input").fill("请回答 Mock answer。");
await page.locator(".composer-input").press("Enter");
await page.locator(".working-pill").waitFor({ timeout: 10_000 });
await page.waitForFunction(
  () => !document.querySelector(".working-pill"),
  undefined,
  { timeout: 60_000 },
);
await page.locator(".reasoning-body").first().waitFor({ state: "attached", timeout: 10_000 });
await page.locator(".reasoning-block").first().locator("summary").click();
await page.locator(".reasoning-body").first().waitFor({ state: "visible", timeout: 10_000 });
const reasoning = await page.locator(".reasoning-body").first().innerText();
const answer = await page.locator(".assistant-message .markdown").last().innerText();
console.log("reasoning:", reasoning.trim());
console.log("answer:", answer.trim());
if (!reasoning.includes("Deterministic reasoning")) {
  throw new Error("persisted reasoning was not rendered in the real app");
}
if (!answer.includes("Mock answer from real sidecar")) {
  throw new Error("mock answer was not rendered in the real app");
}
const lastRequest = chatRequests.filter(Boolean).at(-1);
if (!lastRequest) throw new Error("mock provider did not receive a chat request");
if (lastRequest.max_tokens !== 8192 || "max_completion_tokens" in lastRequest) {
  throw new Error(
    `unexpected request token limit: max_tokens=${lastRequest.max_tokens}, ` +
      `max_completion_tokens=${lastRequest.max_completion_tokens}`,
  );
}
const systemText = (lastRequest.messages ?? [])
  .filter((message) => message.role === "system")
  .map((message) => message.content)
  .join("\n");
if (
  !systemText.includes("Output limit: at most 8192 tokens") ||
  !systemText.includes("Context window: 128000 tokens")
) {
  throw new Error("system prompt did not include the configured token limits");
}
await shot("v13-tauri-reasoning");

// Permission-mode switching and persistent warning.
await page.locator(".composer-pill").filter({ hasText: "工作区内修改" }).click();
await page.locator(".menu-popup").waitFor();
await page.getByRole("menuitemradio", { name: /完全权限/ }).click();
await page.locator(".full-access-warning").waitFor();
await shot("v13-tauri-full-access");
await page.locator(".composer-pill").filter({ hasText: "完全权限" }).click();
await page.getByRole("menuitemradio", { name: /工作区内修改/ }).click();
await page.locator(".full-access-warning").waitFor({ state: "detached" });
await toastGone();

// Rename via sidebar, switch away and back to prove reasoning persistence.
const activeItem = page.locator(".session-item.is-active");
await activeItem.locator('button[aria-label="重命名会话"]').click();
const renameInput = page.locator(".session-rename-input");
await renameInput.fill(sessionTitle);
await renameInput.press("Enter");
await page.getByText(sessionTitle).first().waitFor({ timeout: 10_000 });
const otherSession = page.locator(".session-item:not(.is-active)").first();
const otherTitle = (await otherSession.locator(".session-item-title").innerText()).trim();
await otherSession.locator(".session-item-main").click();
await page.waitForTimeout(500);
const renamedSession = page.locator(".session-item", { hasText: sessionTitle }).first();
await renamedSession.locator(".session-item-main").click();
await page.locator(".reasoning-body").first().waitFor({ state: "attached", timeout: 10_000 });
await page.locator(".reasoning-block").first().locator("summary").click();
await page.locator(".reasoning-body").first().waitFor({ state: "visible", timeout: 10_000 });
const persistedReasoning = await page.locator(".reasoning-body").first().innerText();
if (!persistedReasoning.includes("Deterministic reasoning")) {
  throw new Error("reasoning did not survive switching sessions");
}
console.log("switched away to", otherTitle, "and reasoning still persisted");
await shot("v13-tauri-reasoning-persisted");

// Delete the new run through the Runs page.
await page.locator(".sidebar-nav").getByRole("button", { name: "运行记录" }).click();
await page.getByRole("heading", { name: "运行记录", exact: true }).waitFor();
const runWrap = page.locator(".run-row-wrap", { hasText: sessionTitle }).first();
await runWrap.hover();
await runWrap.locator(".run-delete").click();
await page.getByRole("dialog").waitFor();
await shot("v13-tauri-run-delete");
await page.getByRole("dialog").getByRole("button", { name: "删除", exact: true }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await page.waitForTimeout(500);
if ((await page.locator(".run-row-wrap", { hasText: sessionTitle }).count()) !== 0) {
  throw new Error("run log was not deleted");
}

// Delete the temporary session.
await page.getByRole("button", { name: "新对话" }).click();
const sidebarSession = page.locator(".session-item", { hasText: sessionTitle }).first();
await sidebarSession.hover();
await sidebarSession.locator('button[aria-label="删除会话"]').click();
await page.getByRole("dialog").waitFor();
await page.getByRole("dialog").getByRole("button", { name: "删除会话" }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await page.waitForTimeout(500);
if ((await page.locator(".session-item", { hasText: sessionTitle }).count()) !== 0) {
  throw new Error("temporary session was not deleted");
}
await toastGone();

// Remove the temporary provider.
await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
await page.getByRole("heading", { name: "设置", exact: true }).waitFor();
const cleanupCard = page.locator(".provider-card", { hasText: providerName });
await cleanupCard.locator('button[aria-label^="删除"]').click();
await page.getByRole("dialog").waitFor();
await page.getByRole("dialog").getByRole("button", { name: "删除", exact: true }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await page.waitForTimeout(500);
if ((await page.locator(".provider-card", { hasText: providerName }).count()) !== 0) {
  throw new Error("temporary provider was not deleted");
}
await shot("v13-tauri-settings-restored");

if (errors.length > 0) {
  console.error(errors.join("\n"));
  process.exitCode = 1;
} else {
  console.log("tauri v1.3 e2e passed");
}
await browser.close();
mockServer.close();
