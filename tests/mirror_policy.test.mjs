import test from "node:test";
import assert from "node:assert/strict";
import { allows, canSync } from "../supabase/functions/mirror-sync/policy.mjs";

test("only the main publication workflow can write", () => {
  const claims = {
    repository: "taherezm/litigationtracker", repository_id: "1250837555",
    repository_owner_id: "268070065", ref: "refs/heads/main", event_name: "schedule",
    workflow_ref: "taherezm/litigationtracker/.github/workflows/scheduled_update.yml@refs/heads/main",
  };
  assert.ok(canSync(claims));
  assert.ok(canSync({ ...claims, event_name: "workflow_dispatch" }));
  for (const key of Object.keys(claims)) assert.equal(canSync({ ...claims, [key]: "other" }), false);
  assert.equal(canSync({ ...claims, event_name: "pull_request_target" }), false);
});

test("limit REST calls to the mirror's reads and scoped writes", () => {
  const ok = (method, path, params = {}) => allows(method, path, new URLSearchParams(params));
  const page = { select: "case_id,date", order: "row_id.asc", offset: "0", limit: "1000" };
  assert.ok(ok("GET", "rulings", page));
  assert.ok(ok("POST", "cases", { on_conflict: "id" }));
  assert.ok(ok("POST", "entries", { on_conflict: "case_id,entry_number" }));
  assert.ok(ok("POST", "rpc/replace_case_lists"));
  assert.ok(ok("PATCH", "cases", { id: "eq.case-0" }));
  assert.ok(ok("DELETE", "entries", { case_id: "eq.case-1", entry_number: 'in.("1","2")' }));
  assert.ok(ok("DELETE", "cases", { id: 'in.("case-1")' }));
  assert.ok(!ok("DELETE", "cases"));
  assert.ok(!ok("DELETE", "entries", { case_id: "eq.case-1" }));
  assert.ok(!ok("PATCH", "cases", { id: "neq.case-0" }));
  assert.ok(!ok("GET", "cases", { ...page, select: "*,other(*)" }));
  assert.ok(!ok("GET", "other", page));
  assert.ok(!ok("POST", "rpc/other"));
  assert.ok(!ok("POST", "rulings"));
});
