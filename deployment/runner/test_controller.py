import fcntl
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from controller import Controller, GROUP_NAME, LABEL, REPOSITORY, trusted_run


def workflow_run(event="pull_request", branch="feature", workflow="ci.yml",
                 source=REPOSITORY):
    return {
        "id": 42,
        "run_attempt": 2,
        "path": f".github/workflows/{workflow}",
        "event": event,
        "head_branch": branch,
        "repository": {"full_name": REPOSITORY},
        "head_repository": {"full_name": source},
    }


class QueuePolicyTests(unittest.TestCase):
    def test_only_expected_workflows_from_the_same_repository_can_queue(self):
        self.assertTrue(trusted_run(workflow_run()))
        self.assertTrue(trusted_run(workflow_run("push", "main", "docs.yml")))
        self.assertTrue(trusted_run(workflow_run("workflow_dispatch")))
        for run in (
            workflow_run(source="contributor/MaaS-client"),
            workflow_run("push"),
            workflow_run("pull_request_target"),
            workflow_run(workflow="unrelated.yml"),
        ):
            with self.subTest(run=run):
                self.assertFalse(trusted_run(run))

    def test_only_a_queued_job_with_the_exact_label_needs_a_runner(self):
        controller = Controller({"group_id": 17, "controller_id": "test0000"})
        controller.app = Mock()
        controller.app.pages.side_effect = [
            iter([workflow_run(source="contributor/MaaS-client")]),
            iter([workflow_run()]),
            iter([
                {"status": "queued", "labels": ["ubuntu-latest"]},
                {"status": "in_progress", "labels": [LABEL]},
                {"status": "queued", "labels": [LABEL, "other"]},
                {"status": "queued", "labels": [LABEL]},
            ]),
        ]
        self.assertTrue(controller.has_queued_job())
        self.assertIn("/attempts/2/jobs", controller.app.pages.call_args.args[0])

    def test_group_must_match_the_exact_workflow_refs_and_repository(self):
        refs = [
            f"{REPOSITORY}/.github/workflows/{name}@{'1' * 40}"
            for name in ("ci-jobs.yml", "docs-jobs.yml")
        ]
        controller = Controller({
            "group_id": 17, "controller_id": "test0000", "selected_workflows": refs,
        })
        controller.app = Mock()
        controller.app.call.return_value = {
            "name": GROUP_NAME, "visibility": "selected",
            "allows_public_repositories": False, "restricted_to_workflows": True,
            "selected_workflows": refs,
        }
        controller.app.pages.return_value = iter([{"full_name": REPOSITORY}])
        controller.verify_group()
        controller.app.call.return_value["selected_workflows"] = refs[:1]
        with self.assertRaisesRegex(RuntimeError, "workflow policy"):
            controller.verify_group()


class AbandonedJobTests(unittest.TestCase):
    def test_recovery_is_scoped_to_the_current_controller(self):
        controller = Controller({"group_id": 17, "controller_id": "test0000"})
        name = controller.name_prefix + "1" * 32
        another = "maas-ci-17-other000-" + "2" * 32
        with TemporaryDirectory() as temp, patch("controller.subprocess.run") as run:
            state = Path(temp)
            session = state / "job.01234567"
            session.mkdir()
            (session / "egress.log").touch()
            run.side_effect = [
                CompletedProcess([], 0, f"{name}\n{another}\n"),
                CompletedProcess([], 0, ""),
                CompletedProcess([], 0, f"{name}\n{another}\n"),
                CompletedProcess([], 0, ""),
            ]
            self.assertTrue(controller.cleanup_abandoned_jobs(state))
            self.assertEqual(run.call_args_list[1].args[0], ["docker", "rm", "-f", name])
            self.assertEqual(run.call_args_list[3].args[0], ["docker", "network", "rm", name])
            self.assertFalse(session.exists())

    def test_recovery_does_not_touch_an_active_launchers_resources(self):
        controller = Controller({"group_id": 17, "controller_id": "test0000"})
        with TemporaryDirectory() as temp, patch("controller.subprocess.run") as run:
            state = Path(temp)
            with (state / "job.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertFalse(controller.cleanup_abandoned_jobs(state))
            run.assert_not_called()
