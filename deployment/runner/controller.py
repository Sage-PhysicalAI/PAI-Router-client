#!/usr/bin/env python3
"""Reconcile one ephemeral MaaS-client build runner."""
import argparse
import base64
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import time
import urllib.error
import urllib.request
from uuid import uuid4

REPOSITORY = "PJ-EAI/MaaS-client"
GROUP_NAME = "MaaS-Client"
LABEL = "maas-ci-build"
REPO_API = "/repos/" + REPOSITORY
ORG_API = "/orgs/PJ-EAI"
WORKFLOWS = {".github/workflows/ci.yml", ".github/workflows/docs.yml"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, url):
        return None


def request(method, path, token, payload=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "User-Agent": "maas-runner-controller",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body = json.dumps(payload).encode() if payload is not None else None
    query = urllib.request.Request("https://api.github.com" + path, body, headers, method=method)
    try:
        with urllib.request.build_opener(NoRedirect()).open(query, timeout=20) as response:
            raw = response.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise RuntimeError("GitHub response too large")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        if method == "DELETE" and exc.code == 404:
            return None
        raise RuntimeError(f"GitHub API {method} {path.split('?')[0]} returned {exc.code}") from None


def encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


class App:
    def __init__(self, config):
        self.config = config
        self.token = None
        self.expires = 0

    def call(self, method, path, payload=None):
        now = int(time.time())
        if now >= self.expires - 120:
            header = encode(b'{"alg":"RS256","typ":"JWT"}')
            claims = encode(json.dumps({
                "iat": now - 30, "exp": now + 480, "iss": str(self.config["app_id"]),
            }).encode())
            signing_input = header + b"." + claims
            signed = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", self.config["key_file"]],
                input=signing_input, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                check=True, timeout=10,
            )
            jwt = (signing_input + b"." + encode(signed.stdout)).decode()
            access = request("POST", f"/app/installations/{self.config['installation_id']}/access_tokens", jwt)
            self.token = access["token"]
            self.expires = datetime.fromisoformat(access["expires_at"].replace("Z", "+00:00")).timestamp()
        return request(method, path, self.token, payload)

    def pages(self, path, key):
        for page in range(1, 11):
            separator = "&" if "?" in path else "?"
            items = self.call("GET", f"{path}{separator}per_page=100&page={page}")[key]
            yield from items
            if len(items) < 100:
                return
        raise RuntimeError("GitHub pagination limit reached")


def trusted_run(run):
    if run.get("path", "").split("@", 1)[0] not in WORKFLOWS:
        return False
    if any((run.get(key) or {}).get("full_name") != REPOSITORY
           for key in ("repository", "head_repository")):
        return False
    event = run["event"]
    return event in ("pull_request", "workflow_dispatch") or (
        event == "push" and run["head_branch"] == "main"
    )


class Controller:
    def __init__(self, config):
        self.config = config
        self.app = App(config)
        self.group_api = f"{ORG_API}/actions/runner-groups/{config['group_id']}"
        self.name_prefix = f"maas-ci-{config['group_id']}-{config['controller_id']}-"
        self.child = None

    def verify_installation(self):
        repos = self.app.pages("/installation/repositories", "repositories")
        if [repo["full_name"] for repo in repos] != [REPOSITORY]:
            raise RuntimeError("install the GitHub App on MaaS-client only")

    def verify_group(self):
        group = self.app.call("GET", self.group_api)
        if (group["name"] != GROUP_NAME or group["visibility"] != "selected"
                or group["allows_public_repositories"] or not group["restricted_to_workflows"]
                or set(group["selected_workflows"]) != set(self.config["selected_workflows"])):
            raise RuntimeError("runner group does not match the required workflow policy")
        repos = self.app.pages(self.group_api + "/repositories", "repositories")
        if [repo["full_name"] for repo in repos] != [REPOSITORY]:
            raise RuntimeError("runner group must be limited to MaaS-client")

    def has_queued_job(self):
        for status in ("queued", "in_progress"):
            path = f"{REPO_API}/actions/runs?status={status}"
            for run in self.app.pages(path, "workflow_runs"):
                if not trusted_run(run):
                    continue
                jobs = f"{REPO_API}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
                if any(job["status"] == "queued" and job["labels"] == [LABEL]
                       for job in self.app.pages(jobs, "jobs")):
                    return True
        return False

    def reconcile_registrations(self):
        active_runner = None
        for runner in self.app.pages(self.group_api + "/runners", "runners"):
            name = runner["name"]
            if self.child and name == self.child[1]:
                active_runner = runner
            elif (name.startswith(self.name_prefix) and runner["status"] == "offline"
                  and not runner["busy"]):
                self.app.call("DELETE", f"{ORG_API}/actions/runners/{runner['id']}")
        if self.child:
            child, _, started = self.child
            if time.monotonic() - started > 180 and not (active_runner or {}).get("busy"):
                child.terminate()

    def cleanup_abandoned_jobs(self, state):
        with (state / "job.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False

            owned_name = re.compile(re.escape(self.name_prefix) + r"[0-9a-f]{32}")
            label = "label=org.pj-eai.runner=maas-client"
            for list_command, remove_command in (
                (["ps", "-a", "--format", "{{.Names}}"], ["rm", "-f"]),
                (["network", "ls", "--format", "{{.Name}}"], ["network", "rm"]),
            ):
                names = subprocess.run(
                    ["docker", *list_command, "--filter", label],
                    check=True, capture_output=True, text=True, timeout=20,
                ).stdout.splitlines()
                for name in names:
                    if owned_name.fullmatch(name):
                        subprocess.run(
                            ["docker", *remove_command, name],
                            check=True, capture_output=True, timeout=25,
                        )
                        print(f"Removed abandoned MaaS Docker resource {name}", flush=True)

            for session in state.iterdir():
                if (re.fullmatch(r"job\.[A-Za-z0-9]{8}", session.name)
                        and session.is_dir() and not session.is_symlink()):
                    (session / "egress.sock").unlink(missing_ok=True)
                    (session / "egress.log").unlink(missing_ok=True)
                    session.rmdir()
            return True

    def launch(self):
        name = self.name_prefix + uuid4().hex
        reply = self.app.call("POST", ORG_API + "/actions/runners/generate-jitconfig", {
            "name": name, "runner_group_id": self.config["group_id"],
            "labels": ["self-hosted", "Linux", "X64", LABEL], "work_folder": "_work",
        })
        child = subprocess.Popen(
            [str(Path(__file__).with_name("run-job.sh")), name], stdin=subprocess.PIPE,
        )
        self.child = child, name, time.monotonic()
        with child.stdin as channel:
            channel.write((reply["encoded_jit_config"] + "\n").encode())
        print(f"started ephemeral runner {name}", flush=True)

    def tick(self):
        if self.child:
            result = self.child[0].poll()
            if result is not None:
                _, name, _ = self.child
                self.child = None
                print(f"{name}: container exited ({result})", flush=True)
        self.reconcile_registrations()
        if self.child:
            return
        state = Path(os.environ["MAAS_RUNNER_STATE_DIR"])
        if not self.cleanup_abandoned_jobs(state) or not self.has_queued_job():
            return
        self.verify_installation()
        self.verify_group()
        self.launch()

    def stop(self):
        if self.child and self.child[0].poll() is None:
            self.child[0].terminate()
            self.child[0].wait(timeout=40)


def load_config(path):
    config = json.loads(path.read_text())
    for key in ("app_id", "installation_id", "group_id"):
        if type(config[key]) is not int or config[key] <= 0:
            raise ValueError(f"invalid {key}")
    workflow_ref = re.compile(
        re.escape(REPOSITORY) + r"/\.github/workflows/(ci|docs)-jobs\.yml@[0-9a-f]{40}"
    )
    matches = [workflow_ref.fullmatch(ref) for ref in config["selected_workflows"]]
    if len(matches) != 2 or None in matches or {ref[1] for ref in matches} != {"ci", "docs"}:
        raise ValueError("pin both MaaS reusable workflows to reviewed commit SHAs")
    if not re.fullmatch(r"[a-z0-9]{8}", config["controller_id"]):
        raise ValueError("controller ID must be eight lowercase ASCII letters or digits")
    key = Path(config["key_file"]).stat()
    if not stat.S_ISREG(key.st_mode) or key.st_uid != os.getuid() or key.st_mode & 0o077:
        raise ValueError("GitHub App key must be a private file owned by the service user")
    return config


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("--check", action="store_true", help="validate GitHub access without starting runners")
    args = parser.parse_args()
    controller = Controller(load_config(args.config))
    if args.check:
        controller.verify_installation()
        controller.verify_group()
        registered = list(controller.app.pages(controller.group_api + "/runners", "runners"))
        print(f"GitHub access verified. Queued MaaS job: {controller.has_queued_job()}. "
              f"Registered MaaS group runners: {len(registered)}.")
        return

    with args.config.with_name("controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        controller.verify_installation()
        controller.verify_group()

        def shutdown(_signum, _frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, shutdown)
        delay = 30
        try:
            while True:
                try:
                    controller.tick()
                    delay = 30
                except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
                    print("Runner controller could not reconcile:", str(exc), flush=True)
                    delay = min(delay * 2, 300)
                time.sleep(delay)
        finally:
            controller.stop()


if __name__ == "__main__":
    main()
