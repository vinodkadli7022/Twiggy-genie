// Run against an isolated test server with locally available Playwright and Chrome.
const assert = require("node:assert/strict");
const { chromium } = require("playwright-core");

async function main() {
  const base = new URL(process.env.TWIGGY_TEST_URL);
  assert.equal(base.hostname, "127.0.0.1");
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH,
    headless: true,
  });
  try {
    const context = await browser.newContext();
    const a = await context.newPage();
    const b = await context.newPage();
    const errors = [];
    for (const page of [a, b]) page.on("pageerror", e => errors.push(e.message));
    await a.goto(base.href);
    await a.locator(".tag").first().waitFor();
    await a.evaluate(async () => {
      const headers = {Authorization: "Bearer " + localStorage.getItem("twiggy.token"), "Content-Type": "application/json"};
      for (const [path, method, data] of [
        ["profile", "PUT", {budget: 5000}],
        ["cart", "POST", {dish_id: "D0001", quantity: 7}],
      ]) {
        const response = await fetch("/api/" + path, {method, headers, body: JSON.stringify(data)});
        if (!response.ok) throw Error(await response.text());
      }
    });
    await b.goto(base.href);
    await b.locator(".tag").first().waitFor();
    async function turn(page, action) {
      const reply = page.waitForResponse(r => r.url() === new URL("/api/chat", base).href);
      await action();
      assert.equal((await reply).status(), 200);
      await page.waitForFunction(() => !document.querySelector("#send").disabled);
    }
    async function say(page, message) {
      await page.locator("#message").fill(message);
      await turn(page, () => page.locator("#message").press("Enter"));
    }
    async function orders() {
      return a.evaluate(async () => {
        const r = await fetch("/api/orders", {headers: {Authorization: "Bearer " + localStorage.getItem("twiggy.token")}});
        return (await r.json()).orders;
      });
    }
    await say(a, "review cart");
    await say(b, "review cart");
    await turn(a, () => a.locator(".consent:enabled").click());
    assert.equal((await orders()).length, 0);
    await say(b, "yes");
    assert.equal((await orders()).length, 0);
    await turn(b, () => b.locator(".consent:enabled").click());
    const result = await orders();
    assert.equal(result.length, 1);
    assert.equal(result[0].receipt.total, 2401);
    assert.deepEqual(errors, []);
    console.log("PASS: stale view rejected; typed first consent and second button placed one INR 2401 order.");
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
