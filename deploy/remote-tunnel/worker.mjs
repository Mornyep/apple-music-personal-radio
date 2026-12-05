// The public address of the radio's remote entry.
//
// It adds no logic of its own: a request for one of the paths the MCP server
// serves is passed, unchanged, through a Workers VPC binding and a Cloudflare
// Tunnel to 127.0.0.1 on the Mac. Authentication happens on the Mac (OAuth with a
// pairing code); this Worker holds no secret, stores nothing and logs nothing.
//
// Anything else gets a 404 here, so the Mac only ever sees the handful of paths
// it actually implements.

const UPSTREAM = "http://127.0.0.1:8765";
const EXACT = new Set(["/mcp", "/pair", "/authorize", "/token", "/register", "/revoke"]);
const METHODS = new Set(["GET", "POST", "DELETE", "OPTIONS"]);
const MAX_BODY_BYTES = 256 * 1024; // the Mac enforces the same limit on what it actually reads

function allowed(pathname) {
  return EXACT.has(pathname) || pathname.startsWith("/.well-known/oauth-");
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!allowed(url.pathname) || !METHODS.has(request.method)) {
      return new Response("Not found\n", { status: 404 });
    }
    const declared = Number(request.headers.get("content-length") || 0);
    if (!Number.isFinite(declared) || declared > MAX_BODY_BYTES) {
      return new Response("Request too large\n", { status: 413 });
    }
    const headers = new Headers(request.headers);
    headers.delete("cf-connecting-ip"); // the Mac has no use for the caller's address
    headers.delete("x-forwarded-for");
    headers.delete("x-real-ip");
    const hasBody = request.method === "POST";
    const upstream = new Request(UPSTREAM + url.pathname + url.search, {
      method: request.method,
      headers,
      body: hasBody ? request.body : undefined,
      redirect: "manual", // /authorize and /pair answer with redirects meant for the browser
    });
    try {
      return await env.RADIO.fetch(upstream); // streamed through as it arrives
    } catch (error) {
      return new Response("The radio's Mac cannot be reached right now.\n", {
        status: 502,
        headers: { "Cache-Control": "no-store" },
      });
    }
  },
};
