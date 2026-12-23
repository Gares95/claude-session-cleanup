"""Run the shared contract fixtures (contract/fixtures) through this backend.

The adapter builds real SessionUnit objects, groups them with the real
discovery grouping code (descendants become continuation links), and runs
the real policy engine.

Contract version 2 is stable; version 1 is stable and frozen. Version-1
fixtures run with ``select_all`` off; version-2 fixtures state it.
"""

import copy
import datetime as dt
import glob
import hashlib
import json
import os

from claude_session_cleanup import SCHEMA_VERSION, report
from claude_session_cleanup.config import SANITIZE_RE
from claude_session_cleanup.discovery import SessionUnit, build_groups
from claude_session_cleanup.fsutil import Issue
from claude_session_cleanup.policy import PROTECTION_REASONS, REASON_ORDER, Policy, build_plan
from schema_check import validate
from support import IsolatedTestCase

CONTRACT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "contract")
CASES = sorted(glob.glob(os.path.join(CONTRACT, "fixtures", "*.json")))
# Fixture skips follow the capabilities this backend reports in every preview
# (contract SPEC section 6), never a separate list.
BACKEND_CAPABILITIES = {key: value for key, value in report.CAPABILITIES.items() if isinstance(value, bool)}

# Stable contract version 1, as released (SHA256SUMS at the version-1 release,
# with SPEC.md now kept as SPEC-v1.md). These files never change.
STABLE_V1 = {
    "SPEC-v1.md": "333213b802e4440b511175b595f02b95f1de64e0d2cd2820bda383bff62f4271",
    "codex-handoff.md": "3b6abe696f56a1ca764f7bcf79c0226179dd2b904990f93013dc5734c0d15a5b",
    "preview-v1.schema.json": "564dd17088822e05ef00bf4d38b488d048dd66296986d3b94228aca57f58a80a",
    "fixtures/01-age-only.json": "e946f04203564669de9ac3aa7a3d0c780bffae65ba288a60a38d460b9ba89060",
    "fixtures/02-keep-latest.json": "160b82ffb654c0858f8521b1fedc8aef864c21e27bbc107ca6693a4d1356fe0d",
    "fixtures/03-combined-old-within-latest.json": "6bc37fc5a7ea31fe1cd510bc806d1b611793a50cc8c696e70317b7c2fcb08201",
    "fixtures/04-combined-new-outside-latest.json": "5384a04ae455fb4a5c09543e9842ea2c14264579ef6269bc33c675faef30b4fb",
    "fixtures/05-exact-project-boundary.json": "2ebd0e200878c002384ff87583fe2662f06fc5e9422afb63e2cea3def387710d",
    "fixtures/06-all-projects.json": "304b55d53849994516b92a9d3b22d33c4bbb31c90f6f7016d0909f834b9af221",
    "fixtures/07-old-root-recent-descendant.json": "03d5d9fa3e62252b4d44b3f40be241cf45eb4e893d023bc03957f64fe5fc8308",
    "fixtures/08-latest-n-counts-groups.json": "057b16f6a8236d8e56c5b72db5f67d74b062c9cd64af24174b36a334b22f7799",
    "fixtures/09-protected-descendant.json": "701d4ffc77ea24b2cb9dcbf1e0d09da6a353150fb0b973bfbfd54c5c65cfb069",
    "fixtures/10-protected-occupies-rank.json": "25b92188bc1884562bbc3b16c29d9d729212a0ff61edc9e94a1c0c399aeb4a23",
    "fixtures/11-related-outside-scope.json": "fd777cd8085ed45de1e048740d2fecede3684cb7fe1a0fc83f807d4ba661bb55",
    "fixtures/12-equal-activity-tie-break.json": "d29e32b5a847e97d17f32a1dc8680fc3d83918bfb8f2fb4e59cbff806d60e017",
    "fixtures/13-malformed-root-excluded.json": "a1da523203977941943e6fed0e3de24946ef42f220c042251d5dc582d541570d",
    "fixtures/14-malformed-descendant-excluded.json": "ab2650f7111c4947f473b8f0d217c3bb54d963d3b5fc61e1b243231a3b5b1840",
    "fixtures/15-pinned-group-protected.json": "8b38291ec83b67e5a22d4ecb95a162b95da64e0c6daac4dedb371eeb74f443ed",
}


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def cases(version: int) -> list[str]:
    return [path for path in CASES if load(path)["version"] == version]


def _unit(spec: dict, now: dt.datetime, children: list[str]) -> SessionUnit:
    malformed = spec["metadata"] == "malformed"
    activity = now - dt.timedelta(hours=spec["hours_ago"])
    return SessionUnit(
        session_id=spec["id"],
        project_dir_name=SANITIZE_RE.sub("-", spec["project"]),
        identity="missing" if malformed else "verified",
        project_path=None if malformed else spec["project"],
        recorded_cwds=(), title=None, title_source=None, created_at=None,
        transcript_mtime=activity, transcript_bytes=0, content_last_at=None,
        last_activity=activity, last_activity_source="transcript-mtime",
        artifacts=(), unit_bytes=0, subagent_count=0, entrypoints=(), claude_versions=(),
        continued_in=tuple(sorted(children)), shared_data_links=(),
        issues=(Issue("unparseable-transcript", spec["id"]),) if malformed else (),
        warnings=(), unknown_artifacts=(),
    )


def evaluate(case: dict) -> dict:
    now = dt.datetime.fromisoformat(case["evaluated_at"].replace("Z", "+00:00"))
    children: dict[str, list[str]] = {}
    for spec in case["sessions"]:
        if spec["parent"] is not None:
            children.setdefault(spec["parent"], []).append(spec["id"])
    units = tuple(_unit(spec, now, children.get(spec["id"], [])) for spec in case["sessions"])
    groups, _ = build_groups(units)
    hours = case["policy"]["older_than_hours"]
    policy = Policy(
        older_than=dt.timedelta(hours=hours) if hours is not None else None,
        keep_latest=case["policy"]["keep_latest"],
        select_all=case["policy"]["select_all"] if case["version"] == 2 else False,  # version-1 cases predate --all
        project_mode=case["scope"]["mode"],
        project_path=case["scope"]["path"] or "/",
        min_idle=dt.timedelta(seconds=1),  # Claude-only guard, not modelled by the fixtures
    )
    protections = {spec["id"]: "running" for spec in case["sessions"] if spec["state"] == "running"}
    plan = build_plan(groups, policy, now=now, session_protections=protections)
    return {d.group.group_id: (d.status, d.rank, d.reasons) for d in plan.decisions}


class ConformanceTests(IsolatedTestCase):
    def test_fixture_set_is_present(self) -> None:
        self.assertEqual(15, len(cases(1)))
        self.assertGreaterEqual(len(cases(2)), 1)
        self.assertEqual(len(CASES), len(cases(1)) + len(cases(2)))
        for name in ("SPEC.md", "SPEC-v1.md", "preview-v1.schema.json", "preview-v2.schema.json",
                     "compatibility-matrix.md", "codex-handoff.md"):
            self.assertTrue(os.path.isfile(os.path.join(CONTRACT, name)), name)

    def test_skip_capabilities_are_the_reported_ones(self) -> None:
        self.factory.session()
        for args in (("--keep-latest", "1"), ("--all",)):
            preview = self.run_json(*args)
            reported = {key: value for key, value in preview["capabilities"].items() if isinstance(value, bool)}
            self.assertEqual(BACKEND_CAPABILITIES, reported)
            self.assertFalse(reported["pinning"])

    def check_fixtures(self, paths: list[str]) -> None:
        for path in paths:
            case = load(path)
            with self.subTest(case=case["id"]):
                self.assertEqual("session-cleanup/conformance-case", case["format"])
                unknown = [cap for cap in case["requires"] if cap not in BACKEND_CAPABILITIES]
                self.assertEqual([], unknown, "fixture requires a capability the contract does not define")
                missing = [cap for cap in case["requires"] if not BACKEND_CAPABILITIES[cap]]
                if missing:
                    self.skipTest(f"backend lacks {missing}")
                actual = evaluate(case)
                expected = {item["group"]: item for item in case["expected"]}
                self.assertEqual(set(expected), set(actual))
                for group_id, item in expected.items():
                    status, rank, reasons = actual[group_id]
                    self.assertEqual(item["status"], status, group_id)
                    self.assertEqual(item["rank"], rank, group_id)
                    self.assertTrue(set(item["reasons_include"]) <= set(reasons), (group_id, reasons))
                    self.assertFalse(set(item.get("reasons_exclude", ())) & set(reasons), (group_id, reasons))

    def test_version_1_fixtures(self) -> None:
        """The unchanged version-1 cases (select_all off). 15-pinned-group-protected is skipped: no pinning."""
        self.check_fixtures(cases(1))

    def test_version_2_fixtures(self) -> None:
        """The version-2 cases (the all-eligible selector)."""
        self.check_fixtures(cases(2))

    def test_select_all_fixture_outcome(self) -> None:
        actual = evaluate(load(os.path.join(CONTRACT, "fixtures", "16-select-all-eligible.json")))
        self.assertEqual({
            "a": ("selected", 1, ("all-eligible",)),
            "b": ("protected", 2, ("running",)),
            "c": ("selected", 3, ("all-eligible",)),
            "d": ("excluded", None, ("project-identity-unknown", "metadata-malformed")),
            "e": ("excluded", None, ("related-outside-scope",)),
            "g": ("selected", 4, ("all-eligible",)),
            "h": ("selected", 5, ("all-eligible",)),
        }, actual)


class ContractConsistencyTests(IsolatedTestCase):
    def registry(self, name: str) -> list[tuple[str, str]]:
        with open(os.path.join(CONTRACT, name), encoding="utf-8") as handle:
            spec = handle.read()
        section = spec.split("### 3.3", 1)[1].split("### 3.4", 1)[0]
        return [(line.split("`")[1], line.split("|")[2].strip()) for line in section.splitlines()
                if line.startswith("| `")]

    def test_reason_registry_matches_spec_table(self) -> None:
        registry = self.registry("SPEC.md")
        self.assertEqual(REASON_ORDER, tuple(code for code, _ in registry))
        self.assertEqual(PROTECTION_REASONS, {code for code, status in registry if status == "protected"})
        self.assertEqual(("selected",), tuple({status for code, status in registry if code == "all-eligible"}))

    def test_version_2_registry_only_adds_all_eligible(self) -> None:
        self.assertEqual([item for item in self.registry("SPEC.md") if item[0] != "all-eligible"],
                         self.registry("SPEC-v1.md"))

    def test_spec_is_the_stable_version_2(self) -> None:
        with open(os.path.join(CONTRACT, "SPEC.md"), encoding="utf-8") as handle:
            spec = handle.read()
        with open(os.path.join(CONTRACT, "SPEC-v1.md"), encoding="utf-8") as handle:
            spec_v1 = handle.read()
        self.assertTrue(spec.startswith("# Session cleanup contract, version 2\n"))
        self.assertIn("Status: **stable, version 2.**", spec)
        self.assertNotIn("draft, version 2", spec)
        self.assertTrue(spec_v1.startswith("# Session cleanup contract, version 1\n"))
        self.assertEqual(2, SCHEMA_VERSION)

    def test_version_2_schema_differs_from_version_1_only_as_documented(self) -> None:
        v1 = load(os.path.join(CONTRACT, "preview-v1.schema.json"))
        v2 = load(os.path.join(CONTRACT, "preview-v2.schema.json"))
        expected = copy.deepcopy(v1)
        for key in ("$id", "title", "description"):
            expected[key] = v2[key]
        expected["properties"]["schema_version"] = {"const": 2}
        policy = expected["properties"]["policy"]
        policy["required"] = ["select_all"] + policy["required"]
        policy["properties"] = {"select_all": {"type": "boolean"}, **policy["properties"]}
        policy["oneOf"] = v2["properties"]["policy"]["oneOf"]
        self.assertEqual(expected, v2)
        self.assertEqual("session-cleanup/preview-v2.schema.json", v2["$id"])
        self.assertIn("draft", v2["title"])  # annotation kept byte-identical at promotion (SPEC §5)

    def test_policy_schema_alternatives_are_exclusive(self) -> None:
        schema = load(os.path.join(CONTRACT, "preview-v2.schema.json"))
        policy_schema = schema["properties"]["policy"]
        base = {"older_than_seconds": None, "cutoff": None, "keep_latest": None, "min_idle_seconds": 3600,
                "combination": "intersection", "ranking_unit": "root-group", "requested_action": None}
        valid = [dict(base, select_all=True), dict(base, select_all=False, keep_latest=1),
                 dict(base, select_all=False, older_than_seconds=3600, cutoff="2026-10-25T11:00:00Z"),
                 dict(base, select_all=False, older_than_seconds=3600, cutoff="2026-10-25T11:00:00Z", keep_latest=2)]
        for policy in valid:
            with self.subTest(policy=policy):
                self.assertEqual([], validate(policy, policy_schema, schema))
                matches = [branch for branch in policy_schema["oneOf"] if not validate(policy, branch, schema)]
                self.assertEqual(1, len(matches))

    def test_fixtures_are_well_formed(self) -> None:
        statuses = {"selected", "retained", "protected", "excluded"}
        for path in CASES:
            case = load(path)
            with self.subTest(case=os.path.basename(path)):
                self.assertIn(case["version"], (1, 2))
                policy = case["policy"]
                if case["version"] == 1:
                    self.assertEqual({"older_than_hours", "keep_latest"}, set(policy))
                    self.assertTrue(all("reasons_exclude" not in item for item in case["expected"]))
                else:
                    self.assertEqual({"select_all", "older_than_hours", "keep_latest"}, set(policy))
                    self.assertIsInstance(policy["select_all"], bool)
                if policy.get("select_all"):
                    self.assertEqual((None, None), (policy["older_than_hours"], policy["keep_latest"]))
                else:
                    self.assertTrue(policy["older_than_hours"] is not None or policy["keep_latest"] is not None)
                ids = [s["id"] for s in case["sessions"]]
                self.assertEqual(len(ids), len(set(ids)))
                roots = {s["id"] for s in case["sessions"] if s["parent"] is None}
                for spec in case["sessions"]:
                    self.assertIn(spec["state"], {"idle", "running", "pinned"})
                    self.assertIn(spec["metadata"], {"valid", "malformed"})
                    if spec["parent"] is not None:
                        self.assertIn(spec["parent"], ids)
                for item in case["expected"]:
                    self.assertIn(item["group"], roots)
                    self.assertIn(item["status"], statuses)
                    self.assertEqual(item["status"] == "excluded", item["rank"] is None)
                    self.assertTrue(set(item["reasons_include"]) <= set(REASON_ORDER))
                    self.assertTrue(set(item.get("reasons_exclude", ())) <= set(REASON_ORDER))
                    self.assertFalse(set(item["reasons_include"]) & set(item.get("reasons_exclude", ())))

    def test_every_emitted_reason_is_registered(self) -> None:
        day = dt.timedelta(days=1)
        self.factory.session(age=40 * day)
        self.factory.session(age=1 * day)
        self.factory.session(prompt=None, age=50 * day)
        self.factory.session(raw=b"not json\n", age=50 * day)
        self.factory.session(cwd=self.factory.project("elsewhere"), age=50 * day)
        self.factory.job("abcdef12", self.factory.session(age=40 * day))
        emitted = set()
        for args in (("--older-than", "7d", "--keep-latest", "1", "--project", "all"), ("--all", "--project", "all")):
            report = self.run_json(*args)
            emitted |= {reason for group in report["groups"] for reason in group["reasons"]}
            self.assertEqual({"selected", "protected", "excluded"} | ({"retained"} if "--keep-latest" in args else set()),
                             {group["status"] for group in report["groups"]})
        self.assertIn("all-eligible", emitted)
        self.assertTrue(emitted <= set(REASON_ORDER), emitted - set(REASON_ORDER))


class ContractIntegrityTests(IsolatedTestCase):
    def test_contract_files_match_checksums(self) -> None:
        """The contract is vendored byte-identically; edits must update SHA256SUMS deliberately."""
        with open(os.path.join(CONTRACT, "SHA256SUMS"), encoding="utf-8") as handle:
            text = handle.read()
        recorded = dict(reversed(line.split("  ", 1)) for line in text.splitlines() if line)
        actual = {}
        for directory, _, files in os.walk(CONTRACT):
            for name in files:
                path = os.path.join(directory, name)
                rel = os.path.relpath(path, CONTRACT).replace(os.sep, "/")
                if rel != "SHA256SUMS":
                    with open(path, "rb") as handle:
                        actual[rel] = hashlib.sha256(handle.read()).hexdigest()
        self.assertEqual(recorded, actual)
        names = [line.split("  ", 1)[1] for line in text.splitlines()]
        self.assertEqual(sorted(names, key=str.encode), names, "SHA256SUMS is sorted byte-wise")
        self.assertTrue(text.endswith("\n") and "\r" not in text)

    def test_stable_version_1_files_are_unchanged(self) -> None:
        for rel, digest in STABLE_V1.items():
            with self.subTest(file=rel):
                with open(os.path.join(CONTRACT, *rel.split("/")), "rb") as handle:
                    self.assertEqual(digest, hashlib.sha256(handle.read()).hexdigest())
        self.assertEqual(15, sum(1 for rel in STABLE_V1 if rel.startswith("fixtures/")))
        self.assertEqual({os.path.relpath(path, CONTRACT).replace(os.sep, "/") for path in cases(1)},
                         {rel for rel in STABLE_V1 if rel.startswith("fixtures/")})
