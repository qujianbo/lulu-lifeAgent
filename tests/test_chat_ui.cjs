// Run with: node --test tests/test_chat_ui.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(
  path.join(__dirname, "../src/app/static/beta_chat.html"),
  "utf8",
);
const context = vm.createContext({ TextDecoder });
vm.runInContext(
  source.slice(
    source.indexOf("function escapeHtml"),
    source.indexOf("function setStatus"),
  ),
  context,
);
vm.runInContext(
  source.slice(
    source.indexOf("async function readEvents"),
    source.indexOf('composer.addEventListener("submit"'),
  ),
  context,
);
function stream(text) {
  const bytes = new TextEncoder().encode(text);
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
        controller.close();
      },
    }),
    { headers: { "content-type": "text/event-stream" } },
  );
}
test("SSE survives split UTF-8, CRLF, comments and multi-line data", async () => {
  const events = [];
  await context.readEvents(
    stream(
      ': heartbeat\r\n\r\nevent: delta\r\ndata: {\r\ndata: "content":"你好\\n世界"}\r\n\r\nevent: done\ndata: {"content":"你好\\n世界"}\n\n',
    ),
    (event, data) => events.push([event, data.content]),
  );
  assert.deepEqual(events, [
    ["delta", "你好\n世界"],
    ["done", "你好\n世界"],
  ]);
});
test("EOF without done and malformed data fail visibly", async () => {
  await assert.rejects(
    context.readEvents(
      stream('event: delta\ndata: {"content":"partial"}\n\n'),
      () => {},
    ),
    /连接中断/,
  );
  await assert.rejects(
    context.readEvents(stream("event: delta\ndata: bad\n\n"), () => {}),
  );
});
test("Error event propagates and JSON responses are rejected", async () => {
  await assert.rejects(
    context.readEvents(
      stream('event: error\ndata: {"message":"failed"}\n\n'),
      (_, data) => {
        throw new Error(data.message);
      },
    ),
    /failed/,
  );
  await assert.rejects(
    context.readEvents(new Response("{}"), () => {}),
    /事件流/,
  );
});
test("Markdown escapes HTML and blocks executable links while rendering tables", () => {
  const html = context.markdown(
    "<img src=x onerror=alert(1)>\n\n[click](javascript:alert(1))\n\n| A | B |\n| --- | --- |\n| **你好** | 世界 |",
  );
  assert.ok(!html.includes("<img"));
  assert.ok(!html.includes('href="javascript:'));
  assert.ok(html.includes("<table>"));
  assert.ok(html.includes("<strong>你好</strong>"));
});

test("Empty completed answers must be shown as errors, not successful blank rows", async () => {
  await assert.rejects(
    context.readEvents(stream('event: done\ndata: {"content":"  "}\n\n'), () => {}),
    /未生成有效回答/,
  );
});
