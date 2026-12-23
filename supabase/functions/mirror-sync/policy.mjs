// This function only trusts signed tokens for this workflow on this repository.
export function canSync(claims) {
  const repo = "taherezm/litigationtracker";
  return claims.repository === repo &&
    claims.repository_id === "1250837555" &&
    claims.repository_owner_id === "268070065" &&
    claims.ref === "refs/heads/main" &&
    claims.workflow_ref === repo + "/.github/workflows/scheduled_update.yml@refs/heads/main" &&
    ["schedule", "workflow_dispatch"].includes(claims.event_name);
}

const keys = new Map([["cases", "id"], ["entries", "case_id,entry_number"], ["case_issues", "case_id,slug"]]);
const tables = new Set([...keys.keys(), "rulings", "claims", "events", "motions"]);

// Allow exactly the REST operations used in scripts/db/sync_supabase.py.
// Never accept a target host, arbitrary headers, an unfiltered delete or a different RPC.
export function allows(method, path, params) {
  const only = (...names) => params.size === names.length && names.every(name => params.has(name));
  if (method === "POST" && path === "rpc/replace_case_lists") return only();
  if (!tables.has(path)) return false;
  if (method === "GET") {
    return only("select", "order", "offset", "limit") && /^[a-z_,]+$/.test(params.get("select")) &&
      /^[a-z_,.]+$/.test(params.get("order")) && /^\d+$/.test(params.get("offset")) &&
      /^\d{1,4}$/.test(params.get("limit")) && Number(params.get("limit")) <= 1000;
  }
  if (!keys.has(path)) return false;
  if (method === "POST") return only("on_conflict") && params.get("on_conflict") === keys.get(path);
  if (method === "PATCH") return path === "cases" && only("id") && params.get("id").startsWith("eq.");
  if (method !== "DELETE") return false;
  if (path === "cases") return only("id") && params.get("id").startsWith("in.(");
  const column = path === "entries" ? "entry_number" : "slug";
  return only("case_id", column) && params.get("case_id").startsWith("eq.") && params.get(column).startsWith("in.(");
}
