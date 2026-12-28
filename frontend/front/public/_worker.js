// The dashboard's name points here, because its DNS is not at Cloudflare: a Worker cannot have such
// a name, but Pages can (ADR-059). Everything goes on to the Worker.
const front = {
  /**
   * @param {Request} request
   * @param {{ DASHBOARD: { fetch: (request: Request) => Promise<Response> } }} env
   */
  async fetch(request, env) {
    if (new URL(request.url).hostname.endsWith(".pages.dev")) {
      return new Response(null, { status: 404 });
    }
    return env.DASHBOARD.fetch(request);
  },
};

export default front;
