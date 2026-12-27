/**
 * Regression check for the composer overlap and auto-scroll behavior.
 * Uses the browser demo bridge; start the Vite dev server first.
 */
import { chromium } from "playwright-core";

const baseUrl = process.argv[2] ?? "http://127.0.0.1:1420/";
const executablePath =
  process.env.CCWERNER_BROWSER ??
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
const browser = await chromium.launch({
  executablePath,
  headless: true,
  args: ["--force-device-scale-factor=1"],
});
const context = await browser.newContext({
  viewport: { width: 1320, height: 620 },
  locale: "zh-CN",
  colorScheme: "light",
});
const page = await context.newPage();
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
await page.locator(".app-shell").waitFor();
await page.locator(".chat-scroll").waitFor();
await page.waitForTimeout(300);

const layout = await page.evaluate(() => {
  const scroll = document.querySelector(".chat-scroll")?.getBoundingClientRect();
  const composer = document.querySelector(".composer-wrap")?.getBoundingClientRect();
  if (!scroll || !composer) throw new Error("chat layout elements missing");
  return {
    scrollBottom: Math.round(scroll.bottom),
    composerTop: Math.round(composer.top),
    overlap: Math.round(scroll.bottom - composer.top),
  };
});
console.log("layout", layout);
if (layout.overlap > 1) throw new Error("composer overlaps the chat scroll area");

await page.locator(".composer-input").fill("请给我一个较长的回答");
await page.locator(".composer-input").press("Enter");
await page.locator(".working-pill").waitFor({ timeout: 5000 });
await page.locator(".chat-scroll").hover();
await page.mouse.wheel(0, -1600);
await page.waitForTimeout(120);
await page.waitForFunction(
  () => !document.querySelector(".working-pill"),
  undefined,
  { timeout: 20_000 },
);
await page.waitForTimeout(400);
const afterRun = await page.locator(".chat-scroll").evaluate((el) => ({
  top: el.scrollTop,
  height: el.scrollHeight,
  client: el.clientHeight,
}));
const distance = afterRun.height - afterRun.top - afterRun.client;
console.log("scroll distance after manual scroll-up:", Math.round(distance));
if (distance < 80) throw new Error("auto-scroll pulled the user back to the bottom");
if (errors.length > 0) throw new Error(errors.join("\n"));
await browser.close();
console.log("scroll/layout check passed");
