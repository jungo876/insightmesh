// Serves the recorded runs to the normal web UI: POST /api/ask becomes a paced SSE replay.
(() => {
  const realFetch = window.fetch.bind(window);
  const norm = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const PAUSE = { plan: 900, agent_started: 250, tool_call: 350, tool_result: 450, guardrail: 500, agent_finished: 500, span_start: 250, answer_delta: 18 };
  let recordings;

  const refuse = (message) => new Response(JSON.stringify({ detail: message }), { status: 422, headers: { "Content-Type": "application/json" } });

  async function replay(init) {
    recordings ??= await (await realFetch("/demo/recordings.json")).json();
    const question = JSON.parse(init.body).question;
    const run = recordings.find((r) => r.questions.some((q) => norm(q) === norm(question)));
    if (!run) return refuse("this is a recorded demo, so only the suggested questions have answers here. Run InsightMesh with an API key to ask your own.");
    const enc = new TextEncoder();
    return new Response(new ReadableStream({
      async start(controller) {
        for (const ev of run.events) {
          await sleep(PAUSE[ev.type] ?? 0);
          controller.enqueue(enc.encode(`data: ${JSON.stringify(ev)}\n\n`));
        }
        controller.close();
      },
    }), { headers: { "Content-Type": "text/event-stream" } });
  }

  window.fetch = (url, init) => (url === "/api/ask" ? replay(init) : realFetch(url, init));
})();
