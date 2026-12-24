#!/usr/bin/env python3
"""Static contract checks for the production workflow."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "scheduled_update.yml"
README_PATH = ROOT / "README.md"


class WorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.readme = README_PATH.read_text(encoding="utf-8")

    def test_quota_heavy_phases_use_separate_schedules(self) -> None:
        self.assertIn("- cron: '17 1 * * *'", self.workflow)
        self.assertIn("github.event.schedule == '17 1 * * *'", self.workflow)
        self.assertIn("- cron: '17 13 * * *'", self.workflow)
        self.assertIn("- cron: '47 18 * * *'", self.workflow)
        self.assertIn("github.event.schedule == '17 13 * * *' || inputs.phase == 'dockets'", self.workflow)
        self.assertIn("github.event.schedule == '47 18 * * *' || inputs.phase == 'discovery'", self.workflow)

    def test_overlapping_runs_queue_instead_of_replacing_each_other(self) -> None:
        self.assertIn("queue: max", self.workflow)
        self.assertNotIn("cancel-in-progress:", self.workflow)

    def test_tests_run_before_live_api_phases(self) -> None:
        tests_at = self.workflow.index("python -m unittest discover -s tests -v")
        dockets_at = self.workflow.index("python scripts/run_docket_update_passes.py")
        discovery_at = self.workflow.index("python scripts/run_discovery_passes.py")
        self.assertLess(tests_at, dockets_at)
        self.assertLess(tests_at, discovery_at)

    def test_discovery_automatically_drains_bounded_candidate_batches(self) -> None:
        self.assertIn("run: python scripts/run_discovery_passes.py", self.workflow)
        self.assertNotIn("run: python scripts/discover_cases.py", self.workflow)
        self.assertIn("MAX_DISCOVERY_CANDIDATES: 5", self.workflow)
        self.assertIn("MAX_DISCOVERY_PASSES_PER_JOB: 20", self.workflow)
        self.assertIn("MAX_DISCOVERY_JOB_SECONDS: 2700", self.workflow)
        self.assertIn("timeout-minutes: 90", self.workflow)

    def test_freshness_is_enforced_after_data_publication(self) -> None:
        publish_at = self.workflow.index("- name: Push data to site repo")
        health_at = self.workflow.index("python scripts/validate_tracker_data.py --enforce-pipeline-freshness")
        self.assertLess(publish_at, health_at)

    def test_publisher_targets_the_sidebar_renderer_and_feeds(self) -> None:
        self.assertIn("validate_site_renderer.py iptl-iu-site/tools/sidebar/index.html", self.workflow)
        self.assertIn("cp data/cases.json data/updates.json iptl-iu-site/tools/sidebar/", self.workflow)
        self.assertIn("git add tools/sidebar/cases.json tools/sidebar/updates.json", self.workflow)
        self.assertNotIn("tools/litigation-tracker/", self.workflow)

    def test_database_follows_published_snapshot_in_a_separate_job(self) -> None:
        update, mirror = self.workflow.split("\n  mirror:\n")
        self.assertLess(update.index("Push data to site repo"), update.index("id: published"))
        self.assertIn("          - mirror", update)
        self.assertNotIn("id-token: write", update)
        self.assertIn("needs: update", mirror)
        self.assertIn("ref: ${{ needs.update.outputs.published_sha }}", mirror)
        self.assertIn("id-token: write", mirror)
        self.assertIn("contents: read", mirror)
        self.assertNotIn("secrets.", mirror)
        self.assertIn("continue-on-error: ${{ inputs.phase != 'mirror' }}", mirror)
        self.assertIn("python -m scripts.db.sync_supabase --github-oidc --strict", mirror)

    def test_daily_budget_and_no_checkpoint_advancement_from_search(self) -> None:
        self.assertIn("CL_REQUESTS_PER_HOUR: ${{ vars.CL_REQUESTS_PER_HOUR }}", self.workflow)
        self.assertIn("MAX_DIRECT_DOCKETS: 28", self.workflow)
        self.assertNotIn("CL_BATCHED_CHANGE_DETECTION: 1", self.workflow)
        self.assertIn("ref: main", self.workflow)
        self.assertNotIn("10 / 100 / 250", self.workflow)

    def test_readme_badge_tracks_the_latest_main_pipeline_run(self) -> None:
        workflow = "https://github.com/taherezm/sidebar/actions/workflows/scheduled_update.yml"
        self.assertIn(f"{workflow}/badge.svg?branch=main)", self.readme)
        self.assertIn(f"{workflow}?query=branch%3Amain)", self.readme)
        self.assertNotIn("badge.svg?branch=main&event=schedule", self.readme)


if __name__ == "__main__":
    unittest.main()
