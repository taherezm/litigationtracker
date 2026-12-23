# Database mirror

The pipeline publishes JSON to the website first. The mirror job reads the same
commit, maps `data/cases.json` through [records.py](../scripts/db/records.py)
and checks the result against PostgreSQL, row by row. The website keeps working
during database maintenance. Changes made directly in the mirror are overwritten
on the next sync. See the [table mapping](../sqlite/README.md) for each source field.

## Run and verify

From **Actions → Sidebar — Scheduled Update → Run workflow**, select `main` and the
`mirror` phase. This tests and republishes the current snapshot without polling
CourtListener or calling the summarizer. The mirror job fails on a missing
configuration, rejected write or mismatch. On scheduled updates, sync errors
appear as warnings after publication. Check the mirror step for seven `[OK]`
lines and `Supabase sync complete.`

```sql
select (select count(*) from public.cases) as cases,
       (select count(*) from public.entries) as filings,
       (select count(*) from public.rulings) as rulings;
select date, case_name, headline from public.activity_feed limit 10;
```

Optional analysis tables remain empty when the source has no corresponding
annotations. Claim labels are available in `cases.claims` independently of the
annotated `claims` ledger.

## Configure a dedicated project

1. Apply [schema.sql](schema.sql) to a dedicated Supabase project. This creates
   seven tables and the activity view. Anonymous and signed-in clients can
   read the public snapshot. Only server-side code can replace lists or write.
2. Deploy [mirror-sync](functions/mirror-sync/index.ts) using the included
   [configuration](config.toml). The handler verifies the short-lived GitHub
   OIDC token itself. It checks the issuer, signing algorithm, audience, expiry,
   repository and owner IDs, workflow file, event and main branch before forwarding
   an allowed operation to the project's Data API. Keep the project key inside
   Supabase. Review [the trust policy](functions/mirror-sync/policy.mjs) before
   transferring the repository or changing the workflow path.
3. Set GitHub Actions repository variable `SUPABASE_URL` to the project URL.
   Verify one manual `mirror` run and set `SUPABASE_MIRROR_ENABLED` to `true`
   for scheduled runs. Set it to `false` to pause automatic syncs.

## Recovery and tests

Run `python -m scripts.db.sync_supabase --dry-run --strict` to validate a
snapshot offline. To test the schema and repeat syncs, the database CI workflow
creates disposable PostgreSQL 17 and runs the mirror suite. Never set
`SUPABASE_TEST_DATABASE_URL` to a shared or production database.

The sync refuses an empty source or unusually large deletions before writing.
By default each table allows up to 5% removals, with a minimum allowance of two
rows. Investigate a refusal against the source history before changing the limit.
Each case's four lists are replaced in one transaction. Other changes commit
per request. After an interruption, rerun the manual mirror phase to reconcile
and verify the full database. Avoid concurrent writers.

For an isolated development project, the direct REST client also accepts
`SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` in a private environment with
`python -m scripts.db.sync_supabase --strict`. Keep credentials out of source
control and client code.
