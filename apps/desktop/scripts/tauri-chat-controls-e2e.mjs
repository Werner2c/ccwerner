/**
 * Real Tauri/WebView2 E2E for inserting while busy and terminating a run.
 *
 * Start the compiled app with:
 *   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9229
 *
 * The script starts a deterministic OpenAI-compatible SSE server with a slow
 * response, adds it as a temporary provider, then verifies the stop control and
 * queued insertion through the real sidecar and LangChain runtime. It removes
 * its temporary provider and session.
 */
import { chromium } from "playwright-core";
import { mkdir } from "node:fs/promises";
import http from "node:http";
import path from "node:path";

const endpoint = process.argv[2] ?? "http://127.0.0.1:9229";
const outDir = path.resolve("artifacts", "screenshots");
await mkdir(outDir, { recursive: true });
const providerName = "E2E Mock Chat Controls";
const modelName = "mock-chat-controls";

function lastUserText(bodyText) {
  try {
    const parsed = JSON.parse(bodyText);
    const messages = Array.isArray(parsed.messages) ? parsed.messages : [];
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index];
      if (message?.role !== "user") continue;
      if (typeof message.content === "string") return message.content;
      if (Array.isArray(message.content)) {
        return message.content
          .map((part) => (typeof part?.text === "string" ? part.text : ""))
          .join("");
      }
    }
  } catch {
    // fall through to the default branch
  }
  return "";
}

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
    if (!request.url?.endsWith("/chat/completions")) {
      response.writeHead(404);
      response.end("not found");
      return;
    }
    const prompt = lastUserText(body);
    const slow = prompt.includes("慢速回答");
    const chunks = slow
      ? [
          {
            id: "mock-slow",
            object: "chat.completion.chunk",
            created: 1,
            model: modelName,
            choices: [
              {
                index: 0,
                delta: { role: "assistant", reasoning_content: "Slow reasoning." },
                finish_reason: null,
              },
            ],
          },
          {
            id: "mock-slow",
            object: "chat.completion.chunk",
            created: 1,
            model: modelName,
            choices: [
              { index: 0, delta: { content: "慢速回答 " }, finish_reason: null },
            ],
          },
          ...Array.from({ length: 70 }, (_, index) => ({
            id: "mock-slow",
            object: "chat.completion.chunk",
            created: 1,
            model: modelName,
            choices: [
              { index: 0, delta: { content: `片段${index} ` }, finish_reason: null },
            ],
          })),
          {
            id: "mock-slow",
            object: "chat.completion.chunk",
            created: 1,
            model: modelName,
            choices: [{ index: 0, delta: {}, finish_reason: "stop" }],
          },
        ]
      : [
          {
            id: "mock-fast",
            object: "chat.completion.chunk",
            created: 1,
            model: modelName,
            choices: [
              {
                index: 0,
                delta: {
                  role: "assistant",
                  content: "FAST-answer-from-real-sidecar",
                },
                finish_reason: null,
              },
            ],
          },
          {
            id: "mock-fast",
            object: "chat.completion.chunk",
            created: 1,
            model: modelName,
            choices: [{ index: 0, delta: {}, finish_reason: "stop" }],
          },
        ];
    response.writeHead(200, {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
      Connection: "keep-alive",
    });
    let index = 0;
    response.on("close", () => {
      index = chunks.length;
    });
    const writeNext = () => {
      if (index >= chunks.length || response.destroyed) {
        if (!response.destroyed) response.end("data: [DONE]\n\n");
        return;
      }
      const chunk = chunks[index++];
      if (response.destroyed) return;
      response.write(`data: ${JSON.stringify(chunk)}\n\n`);
      if (slow) {
        setTimeout(writeNext, 50);
      } else {
        writeNext();
      }
    };
    // The frontend's slow path needs a small delay before the first chunk to
    // let the renderer observe the running state and enable the controls.
    setTimeout(writeNext, slow ? 120 : 0);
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
const waitUntilIdle = async () => {
  await page.waitForFunction(
    () =>
      !document.querySelector(".working-pill") &&
      !document.querySelector(".message-queued"),
    undefined,
    { timeout: 60_000 },
  );
};
const waitForAssistantText = async (text) => {
  await page.waitForFunction(
    (expected) =>
      [...document.querySelectorAll(".assistant-message")].some((node) =>
        (node.textContent ?? "").includes(expected),
      ),
    text,
    { timeout: 60_000 },
  );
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
await page.getByRole("button", { name: "添加模型提供商" }).click();
await page.getByRole("dialog").waitFor();
await page.getByPlaceholder("例如：本地 Qwen").fill(providerName);
await page.getByPlaceholder("https://api.deepseek.com/v1").fill(mockBaseUrl);
await page.getByPlaceholder("deepseek-chat").fill(modelName);
await page.getByPlaceholder("输入 API Key").fill("test-key");
await page.getByRole("dialog").getByRole("button", { name: "保存" }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await page.locator(".provider-card", { hasText: providerName }).waitFor();
await toastGone();

await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();
await page.locator(".composer-model-pill").click();
await page.locator(".menu-popup").waitFor();
await page.getByRole("menuitemradio", { name: modelName, exact: true }).click();

// 1. Streaming output can be terminated through the real sidecar.
await page.locator(".composer-input").fill("慢速回答");
await page.locator(".composer-input").press("Enter");
await page.locator(".working-pill").waitFor({ timeout: 10_000 });
await waitForAssistantText("慢速回答");

// 1a. Leaving a running session must not discard its live turn; returning
// restores the stream, the stop control and exactly one user bubble.
await page.getByRole("button", { name: "新对话" }).click();
await page.getByRole("heading", { name: "今天想完成什么？" }).waitFor();
if (await page.locator(".working-pill").count()) {
  throw new Error("the new-chat view must not inherit another session's busy state");
}
await page.locator(".session-item-main").first().click();
await page.locator(".working-pill").waitFor({ timeout: 10_000 });
await waitForAssistantText("慢速回答");
await page.locator(".session-item.is-active .session-item-main").first().click();
await page.waitForTimeout(400);
const liveUserBubbles = await page
  .locator(".message-row.message-user .user-bubble")
  .filter({ hasText: "慢速回答" })
  .count();
if (liveUserBubbles !== 1) {
  throw new Error(`live user bubble was duplicated after re-selecting the session: ${liveUserBubbles}`);
}
console.log("live turn survived session switching and re-selection");

await page.waitForFunction(
  () => !document.querySelector(".composer-input")?.disabled,
);
await page.getByRole("button", { name: "终止对话" }).click();
await page.locator(".run-cancelled-card").waitFor({ timeout: 30_000 });
await waitUntilIdle();
if (!(await page.locator(".run-cancelled-card").isVisible())) {
  throw new Error("real sidecar cancellation did not show the cancelled state");
}
console.log("real sidecar cancellation passed");
await shot("tauri-chat-cancelled");

// 2. Inserted messages are visible while busy and run after stopping the active run.
await page.locator(".composer-input").fill("慢速回答");
await page.locator(".composer-input").press("Enter");
await page.locator(".working-pill").waitFor({ timeout: 10_000 });
await page.locator(".composer-input").fill("插入后的回答");
await page.getByRole("button", { name: "插入消息" }).click();
await page.locator(".message-queued").getByText("插入后的回答").waitFor();
await page.getByRole("button", { name: "终止对话" }).click();
await waitForAssistantText("FAST-answer-from-real-sidecar");
await waitUntilIdle();
console.log("real sidecar queued insertion passed");
await shot("tauri-chat-inserted");

// Clean up the temporary session and provider.
const activeSession = page.locator(".session-item.is-active");
await activeSession.hover();
await activeSession.locator('button[aria-label="删除会话"]').click();
await page.getByRole("dialog").waitFor();
await page.getByRole("dialog").getByRole("button", { name: "删除会话" }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await page.waitForTimeout(500);
await toastGone();

await page.locator(".sidebar-nav").getByRole("button", { name: "设置" }).click();
await page.getByRole("heading", { name: "设置", exact: true }).waitFor();
const cleanupCard = page.locator(".provider-card", { hasText: providerName });
await cleanupCard.locator('button[aria-label^="删除"]').click();
await page.getByRole("dialog").waitFor();
await page.getByRole("dialog").getByRole("button", { name: "删除", exact: true }).click();
await page.getByRole("dialog").waitFor({ state: "detached" });
await page.waitForTimeout(500);

if (errors.length > 0) {
  console.error(errors.join("\n"));
  process.exitCode = 1;
} else {
  console.log("tauri chat controls e2e passed");
}
await browser.close();
mockServer.close();
