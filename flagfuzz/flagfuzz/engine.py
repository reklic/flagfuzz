"""The fuzzing engine.

Plan (N flags, everything else held at the baseline):
  1 baseline run            all flags as in the baseline environment
  N single-flip runs        one flag flipped
  N*(N-1)/2 pair-flip runs  two flags flipped together

Together these cover all four on/off states of every pair of flags. A test that
fails in a pair run, but not in the baseline and not when either flag is flipped
alone, is an *interaction* failure: the two flags only break when combined.
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable

from .client import Flagsmith, FlagsmithError


@dataclass
class Config:
    flagsmith_url: str = "http://localhost:8000"
    public_url: str = "http://localhost:8000"
    token: str | None = None
    master_api_key: str | None = None
    email: str | None = None
    password: str | None = None
    project: str = "FlagFuzz Demo"
    baseline_env: str = "Production"
    fuzz_env: str = "FlagFuzz"
    test_cmd: str = ""
    test_timeout: float = 600
    only_flags: list[str] = field(default_factory=list)
    skip_flags: list[str] = field(default_factory=list)
    max_flags: int = 12
    shared_dir: str | None = None
    demo: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        env = os.environ.get

        def names(key: str) -> list[str]:
            return [n.strip() for n in env(key, "").split(",") if n.strip()]

        url = env("FLAGSMITH_URL", "http://localhost:8000")
        return cls(
            flagsmith_url=url,
            public_url=env("FLAGSMITH_PUBLIC_URL", url),
            token=env("FLAGSMITH_API_TOKEN") or None,
            master_api_key=env("FLAGSMITH_MASTER_API_KEY") or None,
            email=env("FLAGSMITH_EMAIL") or None,
            password=env("FLAGSMITH_PASSWORD") or None,
            project=env("FLAGSMITH_PROJECT", "FlagFuzz Demo"),
            baseline_env=env("FLAGFUZZ_BASELINE_ENV", "Production"),
            fuzz_env=env("FLAGFUZZ_ENV", "FlagFuzz"),
            test_cmd=env("FLAGFUZZ_TEST_CMD", ""),
            test_timeout=float(env("FLAGFUZZ_TEST_TIMEOUT", "600")),
            only_flags=names("FLAGFUZZ_ONLY_FLAGS"),
            skip_flags=names("FLAGFUZZ_SKIP_FLAGS"),
            max_flags=int(env("FLAGFUZZ_MAX_FLAGS", "12")),
            shared_dir=env("FLAGFUZZ_SHARED_DIR") or None,
            demo=env("FLAGFUZZ_DEMO", "").lower() in ("1", "true", "yes"),
        )

    def client(self) -> Flagsmith:
        return Flagsmith(
            self.flagsmith_url,
            token=self.token,
            master_api_key=self.master_api_key,
            email=self.email,
            password=self.password,
        )


@dataclass
class Workspace:
    """Everything resolved from Flagsmith that a run needs."""

    client: Flagsmith
    project: dict[str, Any]
    baseline_env: dict[str, Any]
    fuzz_env: dict[str, Any]
    flags: list[dict[str, Any]]  # {name, id, baseline, description}

    @property
    def fuzz_key(self) -> str:
        return self.fuzz_env["api_key"]


def pair_key(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


def run_count(n: int) -> int:
    return 1 + n + n * (n - 1) // 2


def prepare(config: Config, client: Flagsmith | None = None) -> Workspace:
    """Resolve project, environments and flags. Creates the isolated fuzz environment if missing."""
    client = client or config.client()
    client.authenticate(allow_signup=config.demo)

    project = client.find_project(config.project)
    if not project:
        raise FlagsmithError(
            f"Project '{config.project}' not found. Set FLAGSMITH_PROJECT to a project name or id."
        )
    baseline_env = client.find_environment(project["id"], config.baseline_env)
    if not baseline_env:
        raise FlagsmithError(
            f"Baseline environment '{config.baseline_env}' not found in project '{project['name']}'. "
            "Set FLAGFUZZ_BASELINE_ENV."
        )
    fuzz_env = client.find_environment(project["id"], config.fuzz_env)
    if not fuzz_env:
        fuzz_env = client.create_environment(config.fuzz_env, project["id"])
    if fuzz_env["api_key"] == baseline_env["api_key"]:
        raise FlagsmithError(
            "The fuzz environment must be different from the baseline environment: "
            "FlagFuzz flips flags in the fuzz environment."
        )
    if fuzz_env.get("use_v2_feature_versioning"):
        raise FlagsmithError(
            f"Environment '{fuzz_env['name']}' uses v2 feature versioning, which FlagFuzz does not "
            "support yet. Point FLAGFUZZ_ENV at an environment without it."
        )

    baseline_states = client.feature_states(baseline_env["api_key"])
    flags = []
    for feature in sorted(client.features(project["id"]), key=lambda f: f["name"]):
        if feature.get("is_archived"):
            continue
        name = feature["name"]
        if config.only_flags and name not in config.only_flags:
            continue
        if name in config.skip_flags:
            continue
        state = baseline_states.get(int(feature["id"]))
        flags.append(
            {
                "name": name,
                "id": int(feature["id"]),
                "baseline": bool(state["enabled"]) if state else bool(feature.get("default_enabled")),
                "description": feature.get("description") or "",
            }
        )
    if len(flags) > config.max_flags:
        raise FlagsmithError(
            f"{len(flags)} flags would need {run_count(len(flags))} test runs. "
            f"Narrow it down with FLAGFUZZ_ONLY_FLAGS or raise FLAGFUZZ_MAX_FLAGS (now {config.max_flags})."
        )

    workspace = Workspace(client, project, baseline_env, fuzz_env, flags)
    write_shared(config, workspace)
    return workspace


def write_shared(config: Config, workspace: Workspace) -> None:
    """Publish the fuzz environment key so the app under test can pick it up."""
    if not config.shared_dir:
        return
    os.makedirs(config.shared_dir, exist_ok=True)
    path = os.path.join(config.shared_dir, "flagfuzz.json")
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(
            {
                "environment_key": workspace.fuzz_key,
                "environment": workspace.fuzz_env["name"],
                "project": workspace.project["name"],
            },
            fh,
        )
    os.replace(tmp, path)


class Applier:
    """Sets flag states in the fuzz environment and waits until the SDK API serves them."""

    def __init__(self, workspace: Workspace) -> None:
        self.ws = workspace
        self.state_ids: dict[str, int] = {}
        self.current: dict[str, bool] = {}
        states = workspace.client.feature_states(workspace.fuzz_key)
        for flag in workspace.flags:
            state = states.get(flag["id"])
            if not state:
                raise FlagsmithError(
                    f"Flag '{flag['name']}' has no state in environment '{workspace.fuzz_env['name']}'."
                )
            self.state_ids[flag["name"]] = int(state["id"])
            self.current[flag["name"]] = bool(state["enabled"])

    def apply(self, target: dict[str, bool]) -> None:
        changed = False
        for name, enabled in target.items():
            if self.current.get(name) != enabled:
                self.ws.client.set_enabled(self.ws.fuzz_key, self.state_ids[name], enabled)
                self.current[name] = enabled
                changed = True
        if changed:
            self._wait_until_served(target)

    def _wait_until_served(self, target: dict[str, bool], max_wait: float = 15) -> None:
        deadline = time.time() + max_wait
        while True:
            served = self.ws.client.sdk_flags(self.ws.fuzz_key)
            if all(served.get(name) == enabled for name, enabled in target.items()):
                return
            if time.time() > deadline:
                raise FlagsmithError("Flagsmith SDK API did not serve the new flag states in time.")
            time.sleep(0.3)


def run_tests(config: Config, flags: dict[str, bool], env_key: str) -> dict[str, Any]:
    """Run the user's test command once. Returns failed test ids and counts."""
    if not config.test_cmd:
        raise FlagsmithError("No test command. Set FLAGFUZZ_TEST_CMD or pass --test-cmd.")
    with tempfile.TemporaryDirectory(prefix="flagfuzz-") as tmp:
        junit = os.path.join(tmp, "junit.xml")
        cmd = config.test_cmd.replace("{junit}", junit)
        env = dict(os.environ)
        env["FLAGFUZZ_FLAGS"] = json.dumps(flags)
        env["FLAGSMITH_ENVIRONMENT_KEY"] = env_key
        started = time.time()
        try:
            proc = subprocess.run(
                cmd, shell=True, env=env, capture_output=True, text=True, timeout=config.test_timeout
            )
            code, output = proc.returncode, (proc.stdout + proc.stderr)[-4000:]
        except subprocess.TimeoutExpired:
            code, output = 124, f"Timed out after {config.test_timeout:.0f}s"
        duration = time.time() - started

        failed: list[str] = []
        messages: dict[str, str] = {}
        total = 0
        parsed = False
        if os.path.exists(junit):
            try:
                for case in ET.parse(junit).getroot().iter("testcase"):
                    total += 1
                    problem = case.find("failure")
                    if problem is None:
                        problem = case.find("error")
                    if problem is not None:
                        classname = case.get("classname", "")
                        test_id = (classname.split(".")[-1] + "::" if classname else "") + case.get("name", "?")
                        failed.append(test_id)
                        messages[test_id] = (problem.get("message") or problem.text or "")[:400]
                parsed = True
            except ET.ParseError:
                parsed = False
        if not parsed:
            # No JUnit report: fall back to the exit code as a single pass/fail signal.
            total = 1
            if code != 0:
                failed = ["test command"]
                messages["test command"] = output[-400:]
        elif code != 0 and not failed:
            failed = ["test command"]
            messages["test command"] = output[-400:]
        return {
            "failed": sorted(failed),
            "messages": messages,
            "total": total,
            "exit_code": code,
            "duration": round(duration, 2),
        }


def describe(states: dict[str, bool]) -> str:
    return ", ".join(f"{name} = {'on' if on else 'off'}" for name, on in sorted(states.items()))


class Fuzzer:
    """Runs the plan and keeps a JSON-serialisable result that can be polled while it runs."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.lock = threading.Lock()
        self.result: dict[str, Any] = {"status": "idle"}

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return json.loads(json.dumps(self.result))

    def _update(self, **changes: Any) -> None:
        with self.lock:
            self.result.update(changes)

    def run(
        self, workspace: Workspace, on_step: Callable[[dict[str, Any]], None] | None = None
    ) -> dict[str, Any]:
        flags = workspace.flags
        names = [f["name"] for f in flags]
        baseline = {f["name"]: f["baseline"] for f in flags}
        total_runs = run_count(len(names))
        with self.lock:
            self.result = {
                "status": "running",
                "project": workspace.project["name"],
                "baseline_env": workspace.baseline_env["name"],
                "fuzz_env": workspace.fuzz_env["name"],
                "flags": [{k: f[k] for k in ("name", "baseline", "description")} for f in flags],
                "total_runs": total_runs,
                "done_runs": 0,
                "current": "baseline",
                "tests_total": 0,
                "baseline": None,
                "singles": {},
                "pairs": {},
                "findings": [],
                "started_at": time.time(),
                "finished_at": None,
                "error": None,
            }
        applier: Applier | None = None
        try:
            applier = Applier(workspace)

            def step(label: str, flipped: list[str]) -> dict[str, Any]:
                self._update(current=label)
                target = dict(baseline)
                for name in flipped:
                    target[name] = not baseline[name]
                applier.apply(target)
                outcome = run_tests(self.config, target, workspace.fuzz_key)
                outcome["states"] = {name: target[name] for name in flipped}
                if on_step:
                    on_step({"label": label, **outcome})
                return outcome

            base = step("baseline", [])
            base_failed = set(base["failed"])
            with self.lock:
                self.result["baseline"] = base
                self.result["tests_total"] = base["total"]
                self.result["done_runs"] = 1

            single_new: dict[str, set[str]] = {}
            for name in names:
                outcome = step(name, [name])
                new = set(outcome["failed"]) - base_failed
                single_new[name] = new
                outcome["new_failed"] = sorted(new)
                with self.lock:
                    self.result["singles"][name] = outcome
                    self.result["done_runs"] += 1

            for a, b in itertools.combinations(names, 2):
                outcome = step(f"{a} + {b}", [a, b])
                interaction = set(outcome["failed"]) - base_failed - single_new[a] - single_new[b]
                outcome["interaction"] = sorted(interaction)
                with self.lock:
                    self.result["pairs"][pair_key(a, b)] = outcome
                    self.result["done_runs"] += 1

            self._update(findings=self._findings(), status="done", current=None)
        except Exception as exc:  # surfaced to the dashboard / CLI
            self._update(status="error", error=str(exc), current=None)
        finally:
            if applier is not None:
                try:
                    applier.apply(baseline)
                except FlagsmithError:
                    pass
            self._update(finished_at=time.time())
        return self.snapshot()

    def _findings(self) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        with self.lock:
            for key, outcome in self.result["pairs"].items():
                if outcome["interaction"]:
                    findings.append(
                        {
                            "type": "interaction",
                            "flags": key.split("|"),
                            "states": outcome["states"],
                            "tests": outcome["interaction"],
                            "summary": f"Breaks when {describe(outcome['states'])}",
                        }
                    )
            for name, outcome in self.result["singles"].items():
                if outcome["new_failed"]:
                    findings.append(
                        {
                            "type": "single",
                            "flags": [name],
                            "states": outcome["states"],
                            "tests": outcome["new_failed"],
                            "summary": f"Breaks on its own when {describe(outcome['states'])}",
                        }
                    )
            base = self.result["baseline"] or {}
            if base.get("failed"):
                findings.append(
                    {
                        "type": "baseline",
                        "flags": [],
                        "states": {},
                        "tests": base["failed"],
                        "summary": "Already failing in the baseline, before any flag is flipped",
                    }
                )
        findings.sort(key=lambda f: (f["type"] != "interaction", -len(f["tests"])))
        return findings
