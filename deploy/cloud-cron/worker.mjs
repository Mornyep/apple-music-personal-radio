// Radio clock: Cloudflare Cron -> GitHub workflow_dispatch. It has no fetch handler
// (no public URL); its only secret is GITHUB_TOKEN, a fine-grained token limited to
// your own PRIVATE copy of this repository with Actions read/write. The repository is
// named by the GITHUB_REPO variable ("owner/name", see wrangler.jsonc).
const WORKFLOW = "radio-tick.yml";

export default {
  async scheduled(controller, env, ctx) {
    const REPO = env.GITHUB_REPO;
    if (!REPO || REPO.includes("YOUR_")) throw new Error("set GITHUB_REPO in wrangler.jsonc");
    const resp = await fetch(
      `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`,
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GITHUB_TOKEN}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "radio-cron",
        },
        body: JSON.stringify({
          ref: "main",
          inputs: { cron: controller.cron, at: new Date(controller.scheduledTime).toISOString() },
        }),
      },
    );
    // 204 = accepted. Only the status is logged, never the body or headers.
    console.log(`dispatch ${controller.cron} -> ${resp.status}`);
    if (resp.status !== 204) throw new Error(`dispatch failed: ${resp.status}`);
  },
};
