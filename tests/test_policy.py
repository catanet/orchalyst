import copy
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.helpers import ssh_host, temp_env
from orchalyst import core as op


def catalog():
    """Models as Host.catalog() returns them: the newest of each family, then each exact ID."""
    newest = {
        f: {"id": m, "efforts": ["low", "medium", "high", "xhigh", "max"], "agent": op.AGENTS[f]}
        for f, m in zip(
            ["astra", "opus", "sol", "sonnet", "terra", "haiku"],
            [
                "gpt-6.3-astra",
                "claude-opus-5-5",
                "gpt-6.2-sol",
                "claude-sonnet-5-5",
                "gpt-6.1-terra",
                "claude-haiku-5-5",
            ],
        )
    }
    return {**newest, **{m["id"]: m for m in newest.values()}}


class Fixture:
    external = False

    def __init__(self):
        self.p = {
            "id": "p",
            "path": str(Path.home() / "project"),
            "config": {
                "agentRules": "old A",
                "orchestratorRules": "old O",
                "autoReview": True,
                "workersRequestReview": True,
                "autoInjectReview": True,
                "autoInjectCI": False,
                "worker": {"agentConfig": {"permissions": "auto"}},
                "reviewers": [{"harness": "codex"}],
            },
        }
        self.live = {
            "id": "p-1",
            "projectId": "p",
            "mode": "chat",
            "status": "idle",
            "activity": {"state": "idle"},
            "kind": "orchestrator",
            "role": "orchestrator",
            "harness": "claude-code",
            "model": "opus",
            "effort": "xhigh",
        }

    def project(self, pid):
        return copy.deepcopy(self.p)

    def catalog(self):
        return catalog(), []

    def sessions(self, pid):
        return [self.live]

    def get(self, *args):
        return {
            "body": {
                "properties": {
                    "config": {
                        "properties": {k: {} for k in set(self.p["config"]) | set(op.MANAGED)}
                    }
                }
            }
        }

    def call(self, action, **kw):
        if action == "session.get":
            return {"session": self.live}
        assert action == "project.configure"
        self.p["config"] = copy.deepcopy(kw["config"])

    def cli(self, *args):
        assert args[0:3] == ("session", "switch", "p-1") and "--force" not in args
        self.live.update(model=args[4], effort=args[6])
        self.p["config"].setdefault("orchestrator", {"agent": "claude-code"}).setdefault(
            "agentConfig", {}
        )["model"] = args[4]


class Tests(unittest.TestCase):
    def setUp(self):
        self.h = Fixture()
        self.m = catalog()
        self.p = self.h.project("p")
        self.c = op.proposed(self.p, self.m, "adaptive")

    def test_numeric(self):
        self.assertGreater(op.parse_model("gpt-6.10-astra")[1], op.parse_model("gpt-6.9-astra")[1])
        self.assertGreater(op.parse_model("claude-opus-6")[1], op.parse_model("claude-opus-5-5")[1])
        self.assertFalse(op.parse_model("opus")[0])

    def test_dry(self):
        self.assertEqual(self.p, self.h.project("p"))

    def test_idempotent(self):
        self.p["config"] = self.c
        self.assertEqual(self.c, op.proposed(self.p, self.m, "adaptive"))
        self.assertEqual(self.c["orchestratorRules"].count(op.START), 1)

    def test_rules(self):
        for k in ("agentRules", "orchestratorRules"):
            self.assertTrue(self.c[k].startswith(self.p["config"][k]))
            self.assertIn("Private PR review", self.c[k])
            self.assertIn("explicit user instruction", self.c[k])
        self.assertIn("ao report --done", self.c["agentRules"])
        self.assertIn("independent ordinary worker", self.c["orchestratorRules"])
        self.assertNotIn("autoReview", self.c)
        self.assertNotIn("workersRequestReview", self.c)
        self.assertEqual(self.c["worker"]["agentConfig"]["permissions"], "auto")
        for k in ("reviewers", "autoInjectReview", "autoInjectCI"):
            self.assertEqual(self.c[k], self.p["config"][k])

    def test_previous_policy_replaced_in_place(self):
        c = copy.deepcopy(self.c)
        expected = copy.deepcopy(c)
        for key in ("orchestratorRules", "agentRules"):
            expected[key] += "\nkeep my instructions"
            c[key] = expected[key].replace("orchalyst", "orch-policy")
        self.p["config"] = c
        before = copy.deepcopy(self.p)
        flags = op.inspect_project(self.h, self.p, self.m, [])["issues"]
        self.assertTrue(any("Previous policy" in item for item in flags))
        self.assertEqual(op.proposed(self.p, self.m, "adaptive"), expected)
        self.assertEqual(self.p, before)
        self.assertIn("orchalyst check p", expected["orchestratorRules"])
        self.assertNotIn("orch-policy", expected["agentRules"])

    def test_previous_remote_profile(self):
        for profile in ("adaptive", "inherit", "relay"):
            rules = op.policy(profile, "p").replace("orchalyst", "orch-policy")
            self.p["config"]["orchestratorRules"] = rules
            self.assertEqual(op.source_rules(self.p, external=True)[0], profile)

    def test_mixed_markers_refused(self):
        for text in (
            op.LEGACY_START + op.END,
            op.START + op.LEGACY_END,
            op.LEGACY_START + op.LEGACY_END + op.START + op.END,
            op.LEGACY_START + op.START + op.END + op.LEGACY_END,
        ):
            with self.assertRaises(op.Issue):
                op.merged(text, "new")

    def test_backups(self):
        with self.assertRaises(op.Issue):
            op.merged(op.START + "bad", "replace")
        with self.assertRaises(op.Issue):
            op.merged(op.START + op.START + op.END, "bad")
        self.assertEqual(op.merged("abc" + op.START + op.END + "xyz", "new"), "abcnewxyz")

    def test_routing(self):
        for key in op.FAMILIES:
            self.assertEqual(len(op.routes(self.m, key)), 2)
        del self.m["astra"]
        self.assertEqual(op.routes(self.m, "complex")[0][1], "claude-opus-5-5")
        with self.assertRaises(op.Issue):
            op.proposed(self.p, self.m, "adaptive")
        del self.m["opus"]
        self.assertFalse(op.routes(self.m, "complex"))

    def test_profiles(self):
        self.assertEqual(op.detect("You are a relay, not a coordinator."), "relay")
        self.assertIn("relay-only", op.policy("relay", "p"))
        self.assertNotIn("Launch independent", op.policy("relay", "p"))
        self.assertEqual(op.detect("a spawn names no agent"), "inherit")
        self.assertIn("Omit agent", op.policy("inherit", "p"))

    def test_drift(self):
        self.p["config"] = self.c
        active = dict(self.h.live, model="claude-opus-5-5", effort="max")
        w = {
            "role": "worker",
            "id": "p-2",
            "projectId": "p",
            "harness": "codex",
            "model": "gpt-6.2-sol",
            "effort": "medium",
            "autoReviewEnabled": False,
        }

        def ck(tier):
            return op.inspect_project(self.h, self.p, self.m, [active, w], "p-2", tier)["issues"]

        self.assertFalse(ck("standard"))
        self.assertTrue(ck("mechanical"))
        w["autoReviewEnabled"] = True
        self.assertTrue(ck("standard"))
        w.update(model="claude-fable-5-2", harness="claude-code", autoReviewEnabled=False)
        self.assertTrue(ck("complex"))
        self.assertFalse(
            op.inspect_project(
                self.h, self.p, self.m, [active, w], "p-2", "specialist", w["model"]
            )["issues"]
        )

    def test_external(self):
        h = ssh_host("remote", ssh="alias")
        with self.assertRaises(op.Issue):
            h.call("project.configure", id="p", config={})
        with self.assertRaises(op.Issue):
            op.Host("remote", ssh="-oProxyCommand")

    def test_concurrent(self):
        self.h.p["config"]["autoInjectCI"] = True
        with self.assertRaises(op.Issue):
            op.write_config(self.h, self.p, self.c)

    def test_setup_restore(self):
        import argparse

        with (
            temp_env(),
            redirect_stdout(io.StringIO()),
            patch.object(op, "Host", return_value=self.h),
        ):
            args = argparse.Namespace(project="p", action="setup", apply=True, align_idle=True)
            self.assertEqual(op.setup(args), 0)
            self.assertEqual(self.h.p["config"], self.c)
            self.assertEqual(self.h.live["effort"], "high")
            args.action = "restore"
            args.backup = str(next(op.ROOT.glob("backups/*")))
            self.assertEqual(op.setup(args), 0)
            self.assertEqual(self.h.p, self.p)
            self.assertEqual(self.h.live["effort"], "xhigh")

    def test_restore_previous_backup_into_current_install(self):
        import argparse
        import tempfile

        from orchalyst.app.screens import backups

        with (
            tempfile.TemporaryDirectory() as folder,
            redirect_stdout(io.StringIO()),
            patch.object(op, "Host", return_value=self.h),
            patch.object(op, "LEGACY_ROOT", op.Path(folder) / ".orch-policy"),
            patch.object(op, "ROOT", op.Path(folder) / ".orchalyst"),
        ):
            old = copy.deepcopy(self.c)
            for key in ("orchestratorRules", "agentRules"):
                old[key] = old[key].replace("orchalyst", "orch-policy")
            with patch.object(op, "ROOT", op.LEGACY_ROOT):
                op.snapshot(self.p, old, None, None)
            self.h.p["config"] = old
            source = next(op.LEGACY_ROOT.glob("backups/*"))
            content = source.read_bytes()
            self.assertEqual(backups("p").items[0].value, ("p", str(source)))
            args = argparse.Namespace(
                project="p", action="restore", backup=str(source), apply=False, align_idle=False
            )
            self.assertEqual(op.setup(args), 0)
            self.assertFalse(op.ROOT.exists())
            args.apply = True
            self.assertEqual(op.setup(args), 0)
            self.assertEqual(self.h.p, self.p)
            self.assertEqual(source.read_bytes(), content)
            self.assertEqual(len(list(op.ROOT.glob("backups/*"))), 1)
            self.assertEqual(len(backups("p").items), 2)

    def test_busy(self):
        self.h.live["activity"]["state"] = "working"
        self.assertFalse(op.is_idle(self.h.live))
        with self.assertRaises(op.Issue):
            op.align(self.h, self.p, "p-1", ("claude-code", "claude-opus-5-5", "high"))
        self.assertEqual(self.h.live["model"], "opus")


class ExtendedTests(unittest.TestCase):
    def test_verified_alias(self):
        m = catalog()
        with patch.object(op.Host, "call") as call:

            def data(action, agent, catalogOnly):
                rows = [dict(value) for value in m.values() if value["agent"] == agent]
                if agent == "claude-code":
                    rows.append({"id": "opus", "label": "Opus 5.5"})
                return dict(agentId=agent, models=rows)

            call.side_effect = data
            h = ssh_host("dry", ssh="dry")
            models, _ = h.catalog()
            goal = op.baseline(models)["orchestrator"]
            self.assertEqual(op.match_alias(models, goal, ("claude-code", "opus"))[1], "opus")
            m["opus"]["id"] = "claude-opus-5-6"
            models, _ = h.catalog()
            goal = op.baseline(models)["orchestrator"]
            self.assertEqual(
                op.match_alias(models, goal, ("claude-code", "opus"))[1], "claude-opus-5-6"
            )

    def test_stale(self):
        with (
            patch.object(op.Host, "call", return_value={"stale": True}),
            patch.object(op.time, "sleep"),
        ):
            self.assertFalse(ssh_host("dry", ssh="dry").catalog()[0])

    def test_readonly(self):
        with patch.object(op.Host, "cli", return_value="{}") as cli:
            ssh_host("dry", ssh="dry").call("session.reviews", sessionId="p-1")
            self.assertEqual(cli.call_args.args[1], "session.reviews")

    def test_native_review(self):
        h = ssh_host("dry", ssh="dry")
        s = [dict(id="p-2", projectId="p", role="worker", prs=[dict(state="open")])]
        report = dict(project="p", notes=[], issues=[])
        runs = {
            "reviews": [
                dict(prNumber=1, latestRun=dict(triggerSource="agent", status="running")),
                dict(
                    prNumber=2,
                    latestRun=dict(triggerSource="auto", status="completed", githubReviewId="123"),
                ),
            ]
        }
        with patch.object(h, "call", return_value=runs):
            op.include_reviews(report, h, s, True)
        self.assertIn("agent", report["issues"][0])
        self.assertIn("auto", report["notes"][0])
        self.assertNotIn("123", str(report))

    def test_overlapping_ids(self):
        h = Fixture()
        s = dict(id="p-2", projectId="other", role="worker", autoReviewEnabled=True)
        p = h.p
        p["config"] = op.proposed(p, catalog(), "adaptive")
        self.assertFalse(op.inspect_project(h, p, catalog(), [s])["issues"])

    def test_dryrun_no_writes(self):
        h = Fixture()
        import argparse

        args = argparse.Namespace(project="p", action="setup", apply=False, align_idle=True)
        previous = copy.deepcopy(h.p)
        with (
            patch.object(op, "Host", return_value=h),
            patch.object(op, "snapshot") as record,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(op.setup(args), 0)
            record.assert_not_called()
        self.assertEqual(h.p, previous)
        self.assertEqual(h.live["model"], "opus")

    def test_secret_config(self):
        h = Fixture()
        h.p["config"]["env"] = {"TEST": "redacted"}
        with self.assertRaises(op.Issue):
            op.settings_payload(h, h.p, h.p["config"])


if __name__ == "__main__":
    unittest.main()
