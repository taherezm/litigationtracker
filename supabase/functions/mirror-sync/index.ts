// GitHub Actions supplies an OIDC token, not a Supabase user token.
import { createRemoteJWKSet, jwtVerify } from "npm:jose@6.3.1";
import { allows, canSync } from "./policy.mjs";

const issuer = "https://token.actions.githubusercontent.com";
const jwks = createRemoteJWKSet(new URL(issuer + "/.well-known/jwks"));
const project = new URL(Deno.env.get("SUPABASE_URL")!).origin;
const audience = project + "/functions/v1/mirror-sync";

Deno.serve(async (req) => {
  const token = req.headers.get("authorization")?.match(/^Bearer ([\w.-]+)$/i)?.[1];
  if (!token) return new Response("Authentication required", { status: 401 });
  try {
    const { payload } = await jwtVerify(token, jwks, {
      issuer, audience, algorithms: ["RS256"], requiredClaims: ["exp", "iat"], maxTokenAge: "5m",
    });
    if (!canSync(payload)) return new Response("Workflow not authorized", { status: 403 });
  } catch {
    return new Response("Invalid workflow identity", { status: 401 });
  }

  const url = new URL(req.url);
  const path = url.pathname.match(/^\/(?:functions\/v1\/)?mirror-sync\/(.+)$/)?.[1];
  if (!path || !allows(req.method, path, url.searchParams)) {
    return new Response("Unsupported mirror operation", { status: 403 });
  }

  // Credentials stay inside Supabase. Construct fresh headers and a fixed-origin URL.
  const key = JSON.parse(Deno.env.get("SUPABASE_SECRET_KEYS") || "{}").default ||
    Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  if (!key) return new Response("Database writer unavailable", { status: 503 });
  const headers = new Headers({ apikey: key, "Content-Type": "application/json" });
  if (!key.startsWith("sb_secret_")) headers.set("Authorization", "Bearer " + key);
  if (req.method === "POST" && path !== "rpc/replace_case_lists") {
    headers.set("Prefer", "resolution=merge-duplicates,return=minimal");
  }
  const db = await fetch(project + "/rest/v1/" + path + url.search, {
    method: req.method, headers, body: req.body, redirect: "error",
  });
  if (!db.ok) {
    const error = await db.json().catch(() => ({}));
    return Response.json({ error: "Mirror database request failed", code: error?.code }, { status: db.status });
  }
  return req.method === "GET"
    ? new Response(db.body, { headers: { "Content-Type": "application/json" } })
    : new Response(null, { status: 204 });
});
