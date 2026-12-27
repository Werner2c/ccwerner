/**
 * Attach to a running CCWerner WebView2 instance via CDP and inspect the real
 * desktop page. Start the app with:
 *   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9229
 */
import { chromium } from "playwright-core";

const endpoint = process.argv[2] ?? "http://127.0.0.1:9229";
const out = process.argv[3] ?? "artifacts/screenshots/tauri-cdp.png";
const browser = await chromium.connectOverCDP(endpoint);
const contexts = browser.contexts();
let page = null;
for (const context of contexts) {
  for (const candidate of context.pages()) {
    if (candidate.url().startsWith("http://tauri.localhost")) page = candidate;
  }
}
if (!page) throw new Error("CCWerner page not found over CDP");
const metrics = await page.evaluate(() => ({
  innerWidth: window.innerWidth,
  innerHeight: window.innerHeight,
  outerWidth: window.outerWidth,
  outerHeight: window.outerHeight,
  dpr: window.devicePixelRatio,
  screen: [window.screen.width, window.screen.height, window.screen.availWidth, window.screen.availHeight],
  bodyScrollWidth: document.body.scrollWidth,
  bodyClientWidth: document.body.clientWidth,
  appShell: (() => {
    const el = document.querySelector(".app-shell");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, width: r.width, height: r.height };
  })(),
  chat: (() => {
    const el = document.querySelector(".chat-page");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, width: r.width };
  })(),
  welcome: (() => {
    const el = document.querySelector(".chat-welcome");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, width: r.width };
  })(),
  sidebar: (() => {
    const el = document.querySelector(".sidebar");
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, width: r.width };
  })(),
}));
console.log(JSON.stringify(metrics, null, 2));
await page.screenshot({ path: out });
console.log(`screenshot ${out}`);
await browser.close();
