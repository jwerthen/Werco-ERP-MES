"""Regression coverage for the delivery gates in .github/workflows/.

WHY THIS FILE EXISTS. Three of this repo's CI gates shipped in a state where
they could not fail, and nothing noticed for months -- a gate that fails open
looks exactly like a clean run, which is the same failure mode
``test_precommit_config.py`` was written for:

* ``pr-check.yml``'s frontend ESLint and TypeScript steps ran as
  ``<cmd> 2>/dev/null || echo "completed with warnings"``. The ``|| echo``
  forced exit 0, so a real type error rendered as a green step captioned
  "completed with warnings" -- with the diagnostics sitting in the log,
  unread and unenforced (both tools report on stdout, which was never
  redirected; ``2>/dev/null`` hid only the tools' own failure output).
* ``ci-cd.yml``'s MyPy step carried ``continue-on-error: true`` while mypy was
  in fact clean over all 326 source files -- the gate was decoration, inside a
  status check ("Backend Linting") that IS required by the main ruleset.
* the backend coverage floor sat at 50% against ~81% actual, and the frontend
  jest thresholds at 2% against ~56% actual, so ~30 points of coverage could
  evaporate without turning anything red.

These tests assert the shape of the fix, not the behavior of CI, so they run
anywhere with no runner and no network. They live in the REQUIRED "Backend
Tests" context on purpose: a gate that can silently un-gate itself needs a gate.

ON THE SWALLOWING PATTERNS. A step that is genuinely advisory must say so with
``continue-on-error: true`` and a comment explaining why -- that is this repo's
existing idiom (the Trivy SARIF upload and the two advisory audit copies in
ci-cd.yml all use it) and unlike ``|| true`` it is greppable, shows in the UI as
a distinct outcome, and still surfaces the command's output.
"""

import configparser
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Iterator, Tuple

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
PYTEST_INI = REPO_ROOT / "backend" / "pytest.ini"
JEST_CONFIG = REPO_ROOT / "frontend" / "jest.config.js"
PACKAGE_JSON = REPO_ROOT / "frontend" / "package.json"


def _frontend_script(name: str) -> str:
    """Return frontend/package.json's script body, or "" when it is absent."""
    return json.loads(PACKAGE_JSON.read_text())["scripts"].get(name, "")


# The two workflows that carry the merge-relevant gates.
GATE_WORKFLOWS = ("pr-check.yml", "ci-cd.yml")

# Every job that exists to say "no" to a bad change. The four ci-cd.yml names
# below that match the main ruleset are REQUIRED status checks. Backend Tests
# is the aggregator; the shards are the jobs that actually run pytest.
#
# pr-check.yml's `backend-checks` was REMOVED from this list on 2026-08-13, along
# with the job itself. pr-check.yml's `frontend-checks` was removed later: it
# re-ran ESLint, TypeScript, and Jest already required as Frontend Linting and
# Frontend Tests. The unique `npm run build` moved into Frontend Tests.
# The property that made deleting the backend duplicate safe is pinned by
# TestPrCheckDoesNotDuplicateTheBackendSuite below.
GATE_JOBS = (
    ("ci-cd.yml", "backend-lint"),
    ("ci-cd.yml", "backend-test-shard"),
    ("ci-cd.yml", "backend-test"),
    ("ci-cd.yml", "frontend-lint"),
    ("ci-cd.yml", "frontend-test"),
    ("ci-cd.yml", "landing-check"),
)

# Jobs that run the backend suite. After sharding, that is the matrix job, not
# the required aggregator named `Backend Tests`.
BACKEND_PYTEST_JOB = "backend-test-shard"


def _backend_pytest_steps() -> list:
    return _load_workflow("ci-cd.yml")["jobs"][BACKEND_PYTEST_JOB]["steps"]


def _is_backend_pytest_run(script: str) -> bool:
    return bool(re.search(r"\bpytest\s+tests/", script) or "pytest_shard.py" in script)


# Shell fragments that make a command's exit status meaningless, discard its
# diagnostics, or both. See the module docstring for the sanctioned alternative.
FAILURE_SWALLOWING_FRAGMENTS = ("2>/dev/null", "|| echo", "|| true")

# Coverage ratchets. Backend actual is ~81%; frontend actual, measured on this
# branch, is 56.40 statements / 46.71 branches / 41.31 functions / 56.34 lines.
# Each floor sits a few points under actual to absorb shard/ordering jitter.
EXPECTED_BACKEND_COVERAGE_FLOOR = 78
EXPECTED_JEST_THRESHOLDS = {"statements": 52, "branches": 43, "functions": 38, "lines": 52}


def _load_workflow(name: str) -> dict:
    with open(WORKFLOWS_DIR / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _iter_steps(workflow: dict) -> Iterator[Tuple[str, dict]]:
    """Yield (job_key, step) for every step in the workflow."""
    for job_key, job in (workflow.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            yield job_key, step


class TestNoGateSwallowsItsOwnFailure:
    """Every `run:` in the gate workflows must let a failure be a failure."""

    @pytest.mark.parametrize("workflow_name", GATE_WORKFLOWS)
    def test_no_run_step_discards_its_exit_status_or_output(self, workflow_name: str) -> None:
        workflow = _load_workflow(workflow_name)
        offenders = []
        for job_key, step in _iter_steps(workflow):
            script = step.get("run")
            if not script:
                continue
            for fragment in FAILURE_SWALLOWING_FRAGMENTS:
                if fragment in script:
                    offenders.append(f"{workflow_name} job={job_key} step={step.get('name', '?')!r} has {fragment!r}")

        assert not offenders, (
            "These steps cannot fail and/or hide their output:\n  "
            + "\n  ".join(offenders)
            + "\nIf a step is genuinely advisory use `continue-on-error: true` with a comment "
            "explaining why, so it stays visible and greppable."
        )


class TestGateStepsAreBlocking:
    """`continue-on-error` is the other way to un-gate a gate, and it is silent.

    Unswallowing `|| echo` only closes the shell-level hole; a single
    `continue-on-error: true` on the same step reopens it, reports the job green,
    and is invisible in the checks list. Advisory steps are legitimate -- the
    Trivy SARIF upload and the two audit copies in ci-cd.yml are -- but not
    inside the jobs whose entire purpose is to fail.
    """

    @pytest.mark.parametrize("workflow_name,job_key", GATE_JOBS)
    def test_no_step_in_a_gate_job_is_advisory(self, workflow_name: str, job_key: str) -> None:
        workflow = _load_workflow(workflow_name)
        job = (workflow.get("jobs") or {}).get(job_key)
        assert job is not None, f"{workflow_name} lost its {job_key!r} job -- was it renamed?"

        advisory = [
            step.get("name", step.get("uses", "?")) for step in job.get("steps") or [] if step.get("continue-on-error")
        ]
        assert not advisory, (
            f"{workflow_name} job {job_key} has continue-on-error on: {advisory}. "
            "These jobs exist to block a bad merge; a step that cannot fail reports green. "
            "If the check is genuinely advisory, move it out of this job."
        )


class TestDeploymentHygieneAndLandingGates:
    def test_real_docker_hygiene_checks_run_in_the_required_backend_suite(self):
        pytest_steps = [step for step in _backend_pytest_steps() if _is_backend_pytest_run(step.get("run", ""))]
        assert pytest_steps, "The required backend suite must still run."
        assert all(step.get("env", {}).get("RUN_DOCKER_HYGIENE_TESTS") == "1" for step in pytest_steps)

    def test_landing_typecheck_and_build_block_the_release_pipeline(self):
        workflow = _load_workflow("ci-cd.yml")
        jobs = workflow["jobs"]
        job = jobs["landing-check"]
        assert job["defaults"]["run"]["working-directory"] == "./landing"
        commands = [step.get("run", "") for step in job["steps"]]
        assert "npm ci" in commands
        assert "npm run type-check" in commands
        assert "npm run build" in commands
        assert not job.get("continue-on-error")

        def dependencies(name):
            direct = jobs[name].get("needs", [])
            direct = [direct] if isinstance(direct, str) else direct
            return set(direct).union(*(dependencies(parent) for parent in direct))

        assert "landing-check" in dependencies("deploy-production")

    def test_landing_dependency_audit_is_blocking_in_the_nightly_workflow(self):
        job = _load_workflow("dependency-audit.yml")["jobs"]["npm-audit-landing"]
        audit_steps = [step for step in job["steps"] if step.get("run") == "npm run audit:ci"]
        assert audit_steps
        assert not job.get("continue-on-error")
        assert all(
            step.get("working-directory") == "./landing" and not step.get("continue-on-error") for step in audit_steps
        )
        scripts = json.loads((REPO_ROOT / "landing" / "package.json").read_text())["scripts"]
        assert scripts["type-check"] == "tsc --noEmit"
        assert "--audit-level=high" in scripts["audit:ci"]


class TestPromptLockBaseRefIsTheTestedCommitsParent:
    """The prompt-drift guard's append-only check reads the lock from the tested commit's first parent.

    ``tests/test_prompt_drift_guard.py`` (h) reads ``prompt_lock.json`` at
    ``$PROMPT_LOCK_BASE_REF`` and fails if any existing entry was edited, so a prompt
    change can only go green by APPENDING a higher version. In CI the check FAILS
    when the ref is missing, so it cannot silently become a skip; this test pins the
    other half, in ci-cd.yml's required backend-test job:

    * the pytest step exports ``PROMPT_LOCK_BASE_REF=HEAD^1``. On ``pull_request`` the
      checkout is GitHub's test merge commit, whose first parent is exactly the
      base-branch commit the PR was merged onto; on ``push`` it is the branch tip
      before the pushed commit; on ``workflow_dispatch`` the dispatched commit's
      parent. All three are pinned to the commit under test.
    * the checkout fetches that parent (``fetch-depth`` 2, or 0 for full history):
      the default depth of 1 holds only the tested commit, and ``HEAD^1`` would not
      resolve.

    Why not fetch the base BRANCH by name (the design's first draft): the branch is
    read when the step runs, not when the run was created. If main moved in between
    (a second merge that appended a lock entry), the older run would compare its tree
    with a newer lock and fail with "entry N was removed", for no reason, blocking
    its own ``build`` job. On a push there is no ``base_ref``, so fetching ``main``
    would compare the pushed lock with itself and check nothing.

    Validated both ways: run against the branch-fetch version of ci-cd.yml (an
    ``origin/<base_ref>`` export and a depth-1 checkout), both tests below fail.
    """

    def _steps(self) -> list:
        return _backend_pytest_steps()

    def test_the_guard_reads_the_variable_this_file_pins(self) -> None:
        guard = (REPO_ROOT / "backend" / "tests" / "test_prompt_drift_guard.py").read_text(encoding="utf-8")
        assert 'BASE_REF_ENV = "PROMPT_LOCK_BASE_REF"' in guard

    def test_pytest_compares_the_lock_with_the_tested_commits_first_parent(self) -> None:
        steps = self._steps()
        pytest_step = next((step for step in steps if _is_backend_pytest_run(step.get("run") or "")), None)
        assert pytest_step is not None, "ci-cd.yml's backend test shards no longer run the pytest suite."
        exported = (pytest_step.get("env") or {}).get("PROMPT_LOCK_BASE_REF", "")
        assert exported == "HEAD^1", (
            "The backend pytest step must export PROMPT_LOCK_BASE_REF=HEAD^1 (the first parent of the commit "
            "under test), or the prompt-drift guard's append-only check fails in CI -- or, with a branch name, "
            f"races the branch moving. Found: {exported!r}"
        )

    def test_checkout_fetches_the_first_parent(self) -> None:
        steps = self._steps()
        checkout_index = next(
            (index for index, step in enumerate(steps) if (step.get("uses") or "").startswith("actions/checkout@")),
            None,
        )
        assert checkout_index == 0, "backend-test-shard must check out the repository first."
        depth = (steps[checkout_index].get("with") or {}).get("fetch-depth")
        assert isinstance(depth, int) and (depth == 0 or depth >= 2), (
            "backend-test's checkout must fetch the tested commit's parent (fetch-depth: 2) so that HEAD^1, the "
            f"prompt-lock base, resolves. Found fetch-depth={depth!r}"
        )


# The real-PostgreSQL verifiers e2e.yml must keep running. A floor, not the full set:
# a new verifier step is welcome without touching this list.
E2E_POSTGRES_VERIFIERS = (
    "verify_operations_postgres",
    "verify_fabrication_quoting_postgres",
    "verify_fresh_bootstrap_postgres",
    "verify_audit_deadlock_postgres",
    "verify_labor_ai_lock_order_postgres",
)
_POSTGRES_VERIFIER_RE = re.compile(r"\b(verify_\w+_postgres)\b")
_NODE_TOOLCHAIN_RE = re.compile(r"\b(npm|npx|node|playwright)\b")


def _postgres_verifier_order(workflow: dict) -> Tuple[set, list]:
    """Return (verifier scripts found, steps where a verifier runs after a Node/browser step).

    Checked per job, so moving the verifiers into a job of their own also passes.
    """
    found: set = set()
    offenders = []
    for job_key, job in (workflow.get("jobs") or {}).items():
        first_toolchain = None
        for index, step in enumerate(job.get("steps") or []):
            script = step.get("run") or ""
            uses = step.get("uses") or ""
            verifiers = _POSTGRES_VERIFIER_RE.findall(script)
            found.update(verifiers)
            if verifiers and first_toolchain is not None:
                offenders.append(
                    f"job={job_key} step {index + 1} {step.get('name', '?')!r} runs after "
                    f"step {first_toolchain[0] + 1} {first_toolchain[1]!r}"
                )
            if first_toolchain is None and (uses.startswith("actions/setup-node") or _NODE_TOOLCHAIN_RE.search(script)):
                first_toolchain = (index, step.get("name") or uses)
    return found, offenders


class TestE2EPostgresVerifiersRunFirst:
    """e2e.yml's real-Postgres verifiers must not run behind a Node or browser step.

    They are the only place CI runs this app on PostgreSQL (CLAUDE.md, Migrations), and they
    need only the backend install and the Postgres service. Until 2026-11-08 they sat after
    ``npx playwright install``. When that install broke on the runner image, every run died
    before reaching them, so the verifiers were skipped. That included PR #317's deadlock
    verifier, which never ran in CI. The skip looked like any other red E2E run. With
    the verifiers ahead of every frontend-toolchain step, a Node/npm/browser break cannot
    skip them again.

    Validated both ways: run against the pre-change e2e.yml, the order check fails on all
    four verifier steps.
    """

    def test_every_postgres_verifier_runs_before_any_node_or_browser_step(self) -> None:
        found, offenders = _postgres_verifier_order(_load_workflow("e2e.yml"))

        missing = sorted(set(E2E_POSTGRES_VERIFIERS) - found)
        assert not missing, f"e2e.yml no longer runs these real-Postgres verifiers: {missing}"
        assert not offenders, (
            "These e2e.yml Postgres verifiers run after a Node/npm/browser step, so a frontend "
            "toolchain failure would skip them:\n  " + "\n  ".join(offenders)
        )


_FLOATING_RUNNER_RE = re.compile(r"-latest\b")
_PLAYWRIGHT_INSTALL_RE = re.compile(r"\bplaywright\s+install\b")


def _floating_runner_playwright_jobs(workflow: dict) -> list:
    """Jobs that install Playwright browsers on a floating (``*-latest``) runner image."""
    offenders = []
    for job_key, job in (workflow.get("jobs") or {}).items():
        installs = any(_PLAYWRIGHT_INSTALL_RE.search(step.get("run") or "") for step in job.get("steps") or [])
        runner = job.get("runs-on")
        labels = runner if isinstance(runner, list) else [runner]
        if installs and any(isinstance(label, str) and _FLOATING_RUNNER_RE.search(label) for label in labels):
            offenders.append(f"job={job_key} runs-on={runner!r}")
    return offenders


class TestPlaywrightJobsPinTheirRunnerImage:
    """A job that runs ``playwright install`` must name an explicit runner image.

    ``npx playwright install --with-deps`` supports only the OS images on Playwright's own
    support matrix. When GitHub rolled ``ubuntu-latest`` to 26.04 (~2026-11-08), Playwright
    1.58 refused to install Chromium there and every E2E run, the nightly on main included,
    died at the install step for days without running a test. E2E is non-blocking, so the
    red X looked like ordinary flakiness. Pinning the image means GitHub cannot move it out
    from under the browser install; moving the pin forward is then a deliberate change made
    together with a Playwright bump that supports the new image.

    Validated both ways: against the pre-change e2e.yml (``runs-on: ubuntu-latest``) this
    fails naming ``job=e2e``; against the pinned ``ubuntu-24.04`` it passes.
    """

    @pytest.mark.parametrize("workflow_name", sorted(path.name for path in WORKFLOWS_DIR.glob("*.yml")))
    def test_no_playwright_install_runs_on_a_floating_image(self, workflow_name: str) -> None:
        offenders = _floating_runner_playwright_jobs(_load_workflow(workflow_name))
        assert not offenders, (
            f"{workflow_name}: these jobs install Playwright browsers on a floating runner image, "
            "which GitHub can move to an OS Playwright does not support yet. Pin an explicit "
            "image (e.g. ubuntu-24.04):\n  " + "\n  ".join(offenders)
        )

    def test_the_e2e_workflow_still_installs_playwright(self) -> None:
        # Without this, renaming the install step's command would make the guard above
        # vacuously green: no job would "install Playwright", so none could be flagged.
        jobs = (_load_workflow("e2e.yml").get("jobs") or {}).values()
        assert any(
            _PLAYWRIGHT_INSTALL_RE.search(step.get("run") or "") for job in jobs for step in job.get("steps") or []
        ), "e2e.yml no longer runs `playwright install`; update TestPlaywrightJobsPinTheirRunnerImage"


class TestPrCheckDoesNotDuplicateTheBackendSuite:
    """The backend gate must live in exactly ONE place, and it must still exist.

    Until 2026-08-13 pr-check.yml carried a ``backend-checks`` job that ran the
    whole backend pytest suite -- 5516 tests, ~38 minutes -- on every PR touching
    ``backend/**``, at the same time as ci-cd.yml's ``backend-test`` ran the
    identical suite. Its lint half was a strict subset of ci-cd.yml's
    ``backend-lint``. Neither pr-check.yml job is a required status check (the
    main ruleset requires Backend Tests, Backend Linting, Frontend Tests,
    Frontend Linting, Security Scanning -- all from ci-cd.yml), so the duplicate
    could never change a merge outcome; it only doubled the wait.

    Deleting a gate job is exactly the kind of change this file exists to catch,
    so the deletion is not simply trusted -- it is replaced by the three
    assertions below. The first two stop the duplicate growing back. The third is
    the load-bearing one: it asserts the reason the deletion was safe, so that
    "backend is checked somewhere required" can never quietly become false.

    On how these were validated, since a guard that cannot fail is the exact bug
    this file was written for: the first two were run against the PRE-CHANGE
    pr-check.yml and both failed as intended. The third reads only ci-cd.yml,
    which the removal commit does not touch, so it is green on both sides by
    construction and a pre/post comparison would prove nothing about it -- it was
    instead validated by MUTATION, against a copy of ci-cd.yml whose backend-test
    pytest command had been replaced, and it failed as intended.
    """

    # The four linters pr-check.yml's removed job shared with ci-cd.yml's
    # backend-lint. mypy is deliberately absent -- pr-check never ran it, which
    # is precisely why its job was a subset and not a peer.
    _SHARED_LINTERS = ("black", "isort", "flake8", "bandit")

    def test_pr_check_does_not_run_the_backend_suite(self) -> None:
        workflow = _load_workflow("pr-check.yml")
        offenders = [
            f"job={job_key} step={step.get('name', '?')!r}"
            for job_key, step in _iter_steps(workflow)
            if "pytest" in (step.get("run") or "")
        ]
        assert not offenders, (
            "pr-check.yml runs pytest again: "
            + "; ".join(offenders)
            + ".\nci-cd.yml's REQUIRED 'Backend Tests' job already runs the full suite, and nothing "
            "in pr-check.yml is a required context -- so this is ~38 minutes per PR that cannot "
            "change whether the PR can merge. Put backend work in ci-cd.yml's backend-test instead."
        )

    def test_pr_check_declares_no_backend_scoped_job(self) -> None:
        """A backend job here would re-create the duplicate even without pytest.

        Checks the job key, the job-level ``defaults.run.working-directory``, AND
        every step-level ``working-directory``. The last one is not redundant: a
        job can leave ``defaults`` unset and scope each step individually, which
        is a perfectly ordinary way to write the same job and would otherwise
        walk straight past a defaults-only check.
        """
        workflow = _load_workflow("pr-check.yml")
        offenders = []
        for job_key, job in (workflow.get("jobs") or {}).items():
            if "backend" in job_key.lower():
                offenders.append(f"job key {job_key!r}")
            job_dir = ((job.get("defaults") or {}).get("run") or {}).get("working-directory", "")
            if "backend" in str(job_dir):
                offenders.append(f"{job_key} (job working-directory: {job_dir})")
            for step in job.get("steps") or []:
                step_dir = step.get("working-directory", "")
                if "backend" in str(step_dir):
                    offenders.append(f"{job_key} step {step.get('name', '?')!r} (working-directory: {step_dir})")
        assert not offenders, (
            f"pr-check.yml grew a backend-scoped job again: {offenders}. "
            "The backend gate belongs to ci-cd.yml's required backend-lint / backend-test jobs."
        )

    def test_the_real_backend_gate_still_exists_in_ci_cd(self) -> None:
        """The half that makes the deletion above safe rather than a hole."""
        workflow = _load_workflow("ci-cd.yml")

        test_scripts = [
            step.get("run") or "" for job_key, step in _iter_steps(workflow) if job_key == BACKEND_PYTEST_JOB
        ]
        assert any(_is_backend_pytest_run(script) for script in test_scripts), (
            "ci-cd.yml's backend-test shards no longer run pytest. pr-check.yml's duplicate copy was "
            "deleted on the strength of this job existing -- the backend suite would now run NOWHERE."
        )

        lint_scripts = " ".join(
            step.get("run") or "" for job_key, step in _iter_steps(workflow) if job_key == "backend-lint"
        )
        missing = [tool for tool in self._SHARED_LINTERS if tool not in lint_scripts]
        assert not missing, (
            f"ci-cd.yml's backend-lint job no longer runs: {missing}. pr-check.yml's copy of these "
            "linters was deleted because this job ran them too; dropping them here loses them entirely."
        )


class TestMyPyIsBlocking:
    """ci-cd.yml's MyPy step sits inside the REQUIRED 'Backend Linting' context."""

    def _mypy_step(self) -> dict:
        workflow = _load_workflow("ci-cd.yml")
        for job_key, step in _iter_steps(workflow):
            if job_key == "backend-lint" and "mypy" in (step.get("run") or ""):
                return step
        pytest.fail("No MyPy step found in ci-cd.yml's backend-lint job -- did the job or step get renamed?")

    def test_mypy_step_exists_and_is_not_continue_on_error(self) -> None:
        step = self._mypy_step()
        assert "continue-on-error" not in step, (
            "ci-cd.yml's MyPy step has continue-on-error again. mypy is clean across the app "
            "package; if it has genuinely regressed, fix the annotations rather than re-opening "
            "the gate."
        )

    def test_mypy_uses_the_repo_config(self) -> None:
        # Without --config-file mypy runs with defaults and reports a different
        # (much noisier) set of errors than the documented gate command.
        assert "--config-file=mypy.ini" in self._mypy_step()["run"]


class TestFrontendLintGateMatchesCiCd:
    """The required Frontend Linting job must keep its ESLint and TypeScript gates."""

    @pytest.mark.parametrize("workflow_name,job_key", [("ci-cd.yml", "frontend-lint")])
    def test_eslint_caps_warnings(self, workflow_name: str, job_key: str) -> None:
        workflow = _load_workflow(workflow_name)
        eslint_runs = [
            step["run"] for key, step in _iter_steps(workflow) if key == job_key and "lint" in (step.get("run") or "")
        ]
        assert eslint_runs, f"No ESLint step found in {workflow_name} job {job_key}"
        # frontend/package.json's "lint" is a bare `eslint src --ext .ts,.tsx` with
        # no cap of its own, so the passthrough is what makes warnings fatal.
        assert any("--max-warnings=0" in run for run in eslint_runs), (
            f"{workflow_name}'s ESLint step must pass --max-warnings=0; the package.json script "
            "has no warning cap, so without it a11y regressions pass as warnings."
        )

    @pytest.mark.parametrize("workflow_name,job_key", [("ci-cd.yml", "frontend-lint")])
    def test_typescript_is_checked(self, workflow_name: str, job_key: str) -> None:
        workflow = _load_workflow(workflow_name)
        runs = [step.get("run") or "" for key, step in _iter_steps(workflow) if key == job_key]

        inline = [run for run in runs if "tsc --noEmit" in run]
        delegated = [run for run in runs if "npm run type-check" in run]
        assert inline or delegated, f"{workflow_name} job {job_key} lost its TypeScript check"

        if delegated and not inline:
            # A workflow may call the npm script instead of tsc directly -- that is
            # how the two programs (source + tests) stay in one place. But then the
            # SCRIPT is the gate, so follow the indirection: pointing the step at a
            # script that does not run tsc would satisfy the assertion above while
            # checking nothing, which is precisely the fail-open shape this file exists
            # to catch.
            script = _frontend_script("type-check")
            assert "tsc --noEmit" in script, (
                f"{workflow_name} job {job_key} delegates to `npm run type-check`, but that "
                f"script does not run tsc: {script!r}"
            )

    def test_the_type_check_script_covers_the_test_files_too(self) -> None:
        """The test files must stay inside a tsc program.

        They were outside every one until 2026-08-04: ``tsconfig.json`` excludes
        ``**/*.test.ts(x)``, and CI ran a bare ``tsc --noEmit`` that inherited the
        exclusion, while ts-jest ran transpile-only. 229 test files were checked by
        nothing, which is how ``SPC.tsx`` stayed green for months while being
        non-functional in production -- its test mocked the API client as resolving
        the shape the page wrongly expected, and no gate could see the contradiction.

        Asserting both ``-p`` targets is what stops the test program being quietly
        dropped from the script, which would restore that hole without touching a
        workflow file.
        """
        script = _frontend_script("type-check")
        assert "-p tsconfig.json" in script, "the type-check script must still check the source program"
        assert "-p tsconfig.test.json" in script, (
            "the type-check script must check the TEST program too; without it the test "
            "files are type-checked by nothing (see this test's docstring)"
        )

        test_tsconfig = REPO_ROOT / "frontend" / "tsconfig.test.json"
        assert test_tsconfig.is_file(), "frontend/tsconfig.test.json is missing"
        # Strip // comments -- the file is JSONC, like the tsconfig it extends.
        raw = re.sub(r"^\s*//.*$", "", test_tsconfig.read_text(), flags=re.MULTILINE)
        config = json.loads(raw)
        excluded = " ".join(config.get("exclude", []))
        assert (
            "test" not in excluded
        ), f"tsconfig.test.json must not exclude the test files it exists to cover; exclude={config.get('exclude')!r}"


class TestCoverageFloors:
    def _pytest_ini_floor(self) -> int:
        # Raw parser: pytest.ini's filterwarnings values carry regex punctuation
        # that ConfigParser's %-interpolation would choke on.
        parser = configparser.RawConfigParser()
        parser.read(PYTEST_INI, encoding="utf-8")
        addopts = parser["pytest"]["addopts"]
        match = re.search(r"--cov-fail-under=(\d+)", addopts)
        assert match, "backend/pytest.ini addopts no longer sets --cov-fail-under at all"
        return int(match.group(1))

    def test_backend_floor_is_ratcheted(self) -> None:
        assert self._pytest_ini_floor() >= EXPECTED_BACKEND_COVERAGE_FLOOR, (
            "backend/pytest.ini's --cov-fail-under was lowered. It is the source of truth for the "
            "REQUIRED 'Backend Tests' job, which passes no threshold of its own."
        )

    @pytest.mark.parametrize("workflow_name", GATE_WORKFLOWS)
    def test_workflow_floor_does_not_diverge_from_pytest_ini(self, workflow_name: str) -> None:
        # A CLI --cov-fail-under overrides pytest.ini's addopts, so an explicit
        # copy in a workflow silently pins that job to whatever number it was
        # left at. No override at all is fine (ci-cd.yml's required backend-test
        # job has none and inherits addopts) -- a DIFFERENT one is not.
        workflow = _load_workflow(workflow_name)
        expected = self._pytest_ini_floor()
        explicit = []
        for job_key, step in _iter_steps(workflow):
            for match in re.findall(r"--cov-fail-under=(\d+)", step.get("run") or ""):
                value = int(match)
                explicit.append((job_key, value))
                # Shard jobs cannot meet the suite-wide floor: they run a slice.
                # 0 is allowed only there; the aggregator enforces pytest.ini.
                if job_key == BACKEND_PYTEST_JOB and value == 0:
                    continue
                assert value == expected, (
                    f"{workflow_name} job {job_key} pins --cov-fail-under={value} but "
                    f"backend/pytest.ini says {expected}. Keep them equal, or drop the CLI "
                    "flag and let pytest.ini be authoritative."
                )
        if workflow_name == "ci-cd.yml":
            shard_zeros = [value for job_key, value in explicit if job_key == BACKEND_PYTEST_JOB]
            assert shard_zeros == [0], (
                "backend-test-shard must pass --cov-fail-under=0 so a slice does not fail "
                "the suite floor; the aggregator enforces pytest.ini on the combined data."
            )

    def test_frontend_thresholds_are_ratcheted(self) -> None:
        source = JEST_CONFIG.read_text(encoding="utf-8")
        block = re.search(r"coverageThreshold:\s*\{\s*global:\s*\{(.*?)\}", source, re.DOTALL)
        assert block, "frontend/jest.config.js no longer declares coverageThreshold.global"
        found = {key: int(value) for key, value in re.findall(r"(\w+):\s*(\d+)", block.group(1))}
        lowered = {
            key: (found.get(key), floor) for key, floor in EXPECTED_JEST_THRESHOLDS.items() if found.get(key, 0) < floor
        }
        assert not lowered, (
            f"frontend jest coverage thresholds were lowered (found vs floor): {lowered}. "
            "Raising them is fine and needs no change here; lowering them needs a reason, since "
            "they are the only thing holding frontend coverage in place."
        )


# The deploy workflows and the artifact each one stamps with the commit SHA. The
# frontend marker rides in public/ because Vite copies that directory into the build
# output verbatim; the backend one is read by app/core/config.py into APP_RELEASE.
DEPLOY_WORKFLOWS = ("ci-cd.yml", "deploy-frontend-production.yml")
RELEASE_VERIFIER = REPO_ROOT / ".github" / "scripts" / "verify_release.py"
FRONTEND_RELEASE_MARKER = "frontend/public/release.txt"

# The jobs that deploy to PRODUCTION, and the only ones the release-SHA contract binds.
# ci-cd.yml's deploy-staging is deliberately excluded: it fires on `develop`, a branch
# this repo does not use (every PR merges to main), it stamps nothing, and its services
# have no release endpoint to poll -- so it keeps the older, weaker "did anything
# answer /health" check. It carries the same latent false-failure as production did; if
# `develop` is ever revived, give it this treatment and add it here.
PRODUCTION_DEPLOY_JOBS = (
    ("ci-cd.yml", "deploy-production"),
    ("deploy-frontend-production.yml", "deploy-frontend"),
)

# The single concurrency group both production deploy paths must share. They deploy the
# same Railway services, and Railway keeps one active deployment per service.
PRODUCTION_DEPLOY_GROUP = "production-deploy"

# The failure-path diagnostic every railway-deploying job must run, and the exact CLI
# version all three install steps must pin. See TestRailwayCliIsPinned and
# TestDeployFailuresAreDiagnosable below for why each is guarded.
RAILWAY_DIAGNOSTICS_SCRIPT = REPO_ROOT / ".github" / "scripts" / "railway_diagnostics.sh"
RAILWAY_DIAGNOSTICS_REF = ".github/scripts/railway_diagnostics.sh"
RAILWAY_CLI_INSTALL = "npm install -g @railway/cli"


def _git(*args: str) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(args, cwd=REPO_ROOT, capture_output=True, timeout=15)


def _railway_up_steps(workflow_name: str) -> Iterator[Tuple[str, dict]]:
    """Yield (job_key, step) for every step that runs `railway up`."""
    for job_key, step in _iter_steps(_load_workflow(workflow_name)):
        if "railway up" in (step.get("run") or ""):
            yield job_key, step


class TestDeployFailureSignalIsHonest:
    """The 2026-08-04 false-failure, and the gate that replaced the signal it broke.

    `railway up` exited 1 on two consecutive production deploys (#198, #203) with
    "Failed to stream build logs" roughly 66s after an upload Railway had accepted,
    built and shipped. Its exit status reports whether the CLI could tail a log, not
    whether the deploy landed -- but the job was gated on it, so a healthy deploy went
    red and, because a failed step skips the rest of the job, ALSO skipped the frontend
    deploy, the worker deploy, `verify_launch` and the release tag. Production ran two
    commits the release history denied.

    The fix demotes that exit status to advisory and gates on evidence instead: an
    upload receipt, then a poll of the running service for the SHA this run stamped.
    That trade is only safe while BOTH halves stay in place -- an advisory deploy step
    with no gate behind it is a deploy that cannot fail, which is strictly worse than
    what it replaced. These tests hold the trade open.
    """

    @pytest.mark.parametrize("workflow_name", DEPLOY_WORKFLOWS)
    def test_every_advisory_deploy_step_is_followed_by_a_blocking_gate(self, workflow_name: str) -> None:
        workflow = _load_workflow(workflow_name)
        for job_key, job in (workflow.get("jobs") or {}).items():
            steps = job.get("steps") or []
            for index, step in enumerate(steps):
                if "railway up" not in (step.get("run") or ""):
                    continue
                if not step.get("continue-on-error"):
                    continue  # still gated on its own exit status; nothing to check.
                later = steps[index + 1 :]
                blocking = [s for s in later if s.get("run") and not s.get("continue-on-error")]
                assert blocking, (
                    f"{workflow_name} job {job_key} step {step.get('name')!r} is advisory "
                    "(continue-on-error) but nothing blocking runs after it, so a failed "
                    "deploy would report green. Keep the upload receipt and the release check."
                )

    @pytest.mark.parametrize("workflow_name", DEPLOY_WORKFLOWS)
    def test_advisory_deploy_steps_are_receipted(self, workflow_name: str) -> None:
        """A tolerated exit status is only safe because a rejected upload still fails.

        The CLI prints a "Build Logs:" URL once, when the upload has been accepted and a
        build queued. Grepping the teed log for it is what separates "the flake we mean
        to tolerate" from "the token is wrong and nothing was ever deployed" -- without
        it, a misconfigured token would be discovered only by the release poll timing out.

        The receipt must be bound to THIS step's log file and must itself be blocking.
        An earlier version of this test accepted any later step mentioning "Build Logs:",
        which meant the backend's own receipt could be deleted and the frontend's would
        satisfy it forever.
        """
        workflow = _load_workflow(workflow_name)
        for job_key, job in (workflow.get("jobs") or {}).items():
            steps = job.get("steps") or []
            for index, step in enumerate(steps):
                script = step.get("run") or ""
                if "railway up" not in script or not step.get("continue-on-error"):
                    continue
                logs = re.findall(r'tee "([^"]+)"', script)
                assert logs, (
                    f"{workflow_name} job {job_key} step {step.get('name')!r} tolerates its exit "
                    "status but does not tee its output, so the receipt check has nothing to read."
                )
                receipts = [
                    s
                    for s in steps[index + 1 :]
                    if "Build Logs:" in (s.get("run") or "")
                    and any(log in (s.get("run") or "") for log in logs)
                    and not s.get("continue-on-error")
                ]
                assert receipts, (
                    f"{workflow_name} job {job_key} step {step.get('name')!r} is advisory but no "
                    f"later BLOCKING step greps {logs} for a 'Build Logs:' upload receipt. "
                    "A receipt bound to a different service's log does not gate this one."
                )

    def test_the_release_gate_itself_cannot_be_made_advisory(self) -> None:
        """The one property that makes this whole trade safe.

        Everything else here tolerates a failure somewhere on the promise that the release
        check still blocks. Put `continue-on-error: true` on THAT step and deploy-production
        becomes a job incapable of going red -- strictly worse than the exit status it
        replaced, and invisible in the checks list. The sibling `TestGateStepsAreBlocking`
        does not cover this: its GATE_JOBS list is lint/test jobs only.
        """
        for workflow_name, job_key in PRODUCTION_DEPLOY_JOBS:
            workflow = _load_workflow(workflow_name)
            job = (workflow.get("jobs") or {}).get(job_key)
            assert job is not None, f"{workflow_name} lost its {job_key!r} job -- was it renamed?"

            verifiers = [s for s in job.get("steps") or [] if "verify_release.py" in (s.get("run") or "")]
            assert verifiers, f"{workflow_name} job {job_key} no longer runs the release verifier."
            advisory = [s.get("name", "?") for s in verifiers if s.get("continue-on-error")]
            assert not advisory, (
                f"{workflow_name} job {job_key} made the release check advisory: {advisory}. "
                "That is the single step the advisory deploy steps are traded against -- "
                "with it non-blocking, nothing in this job can fail."
            )

    @pytest.mark.parametrize("workflow_name,job_key", PRODUCTION_DEPLOY_JOBS)
    def test_production_deploys_cannot_overlap(self, workflow_name: str, job_key: str) -> None:
        """Two concurrent deploys make the exact-SHA gate unsatisfiable for the loser.

        Railway keeps ONE active deployment per service, so if two runs deploy the same
        service at once only one run's SHA is ever live. The other polls for a SHA that
        will never appear, burns its full timeout, exits 1, and skips verify_launch and
        the release tag -- reproducing the exact false-failure this file exists to prevent.
        Both workflows must therefore share ONE concurrency group.
        """
        workflow = _load_workflow(workflow_name)
        job = (workflow.get("jobs") or {}).get(job_key) or {}
        concurrency = job.get("concurrency") or workflow.get("concurrency")
        assert concurrency, (
            f"{workflow_name} job {job_key} has no concurrency group, so two production "
            "deploys can overlap and the release check becomes unsatisfiable for the loser."
        )
        group = concurrency.get("group") if isinstance(concurrency, dict) else concurrency
        assert group == PRODUCTION_DEPLOY_GROUP, (
            f"{workflow_name} job {job_key} uses concurrency group {group!r}, expected "
            f"{PRODUCTION_DEPLOY_GROUP!r}. Both workflows deploy werco-frontend; separate "
            "groups do not serialize them against each other."
        )

    def test_production_deploy_verifies_the_release_sha(self) -> None:
        """The replacement gate must compare against THIS run's commit.

        The check it replaced curl'd /health, which the previous container answers just
        as happily -- it proved the site was up, never that the deploy had landed.
        """
        workflow = _load_workflow("ci-cd.yml")
        scripts = [
            step.get("run") or "" for _, step in _iter_steps(workflow) if "verify_release.py" in (step.get("run") or "")
        ]
        assert scripts, "ci-cd.yml no longer verifies the deployed release SHA."
        joined = "\n".join(scripts)
        assert "GITHUB_SHA" in joined, "The release check must compare against the SHA this run deployed."
        for label in ("--label backend", "--label frontend"):
            assert label in joined, f"ci-cd.yml stopped verifying {label.split()[-1]} deploy freshness."

    def test_release_verifier_exists_and_compiles(self) -> None:
        assert RELEASE_VERIFIER.is_file(), f"{RELEASE_VERIFIER} is referenced by the deploy workflows but missing."
        compile(RELEASE_VERIFIER.read_text(encoding="utf-8"), str(RELEASE_VERIFIER), "exec")


class TestDeployLogsCaptureStderr:
    """The teed deploy log must include stderr, because that is where failures land.

    2026-08-20, 16:35 UTC: both production deploys for 08312d3 failed and the log the
    receipt step dumped under "--- deploy log ---" read, in full::

        Indexing...
        Uploading...

    The CLI had in fact also printed ``Deploys have been paused due to an upstream
    issue`` -- naming the cause outright -- but on STDERR, and the deploy steps piped
    only stdout into ``tee``. So the dump the operator actually reads discarded the one
    line that mattered, and a Railway-side incident was indistinguishable from a revoked
    token, an exhausted plan quota, or a CLI release that changed its output. An
    afternoon went into ruling those out by hand.

    This cannot weaken the receipt: "Build Logs:" is printed on stdout, so merging
    stderr into the same stream can only ADD lines to what the grep sees.
    """

    @pytest.mark.parametrize("workflow_name", DEPLOY_WORKFLOWS)
    def test_teed_railway_up_merges_stderr(self, workflow_name: str) -> None:
        offenders = []
        for job_key, step in _railway_up_steps(workflow_name):
            script = step.get("run") or ""
            if "tee" not in script:
                continue  # not teed, so its stderr is already visible in the step output.
            for line in script.splitlines():
                if "railway up" not in line or "tee" not in line:
                    continue
                if "2>&1" not in line:
                    offenders.append(f"{workflow_name} job={job_key} step={step.get('name', '?')!r}")

        assert not offenders, (
            "These `railway up` steps tee only stdout, so the receipt step's "
            "'--- deploy log ---' dump silently drops the CLI's error line:\n  "
            + "\n  ".join(offenders)
            + "\nWrite `railway up ... 2>&1 | tee \"$RUNNER_TEMP/...\"`. See this class's docstring."
        )


class TestRailwayCliIsPinned:
    """`npm install -g @railway/cli` unpinned is a deploy that a release can break.

    The success contract of every production deploy in this repo is a STRING: the
    receipt steps grep the CLI's output for "Build Logs:". An unpinned install means a
    Railway release can reword that line at any time and red-line every deploy with a
    message ("the upload was rejected") that points at the wrong thing entirely. The
    same install also feeds ``railway run`` in "Verify Production Config", whose flag
    set the deploy-production comments already note "can change under us".

    This did NOT cause the 2026-08-20 failure -- the registry's latest was 5.41.2,
    published five days earlier, so the 14:17 success and the 16:35 failure installed
    the identical build. It is guarded because the exposure is real and free to close.

    The pin covers ``@railway/cli`` itself, not its two floating runtime dependency
    ranges (``node-fetch@^3.1.0``, ``tar@^6.1.11``); a global npm install has no
    lockfile, so that residue is accepted rather than fixed here.
    """

    def _install_steps(self, workflow_name: str) -> list:
        return [
            (job_key, step)
            for job_key, step in _iter_steps(_load_workflow(workflow_name))
            if RAILWAY_CLI_INSTALL in (step.get("run") or "")
        ]

    @pytest.mark.parametrize("workflow_name", DEPLOY_WORKFLOWS)
    def test_every_install_pins_an_exact_version(self, workflow_name: str) -> None:
        steps = self._install_steps(workflow_name)
        assert steps, f"{workflow_name} no longer installs the Railway CLI -- was the step renamed?"

        offenders = []
        for job_key, step in steps:
            script = step.get("run") or ""
            for match in re.finditer(re.escape(RAILWAY_CLI_INSTALL) + r"(@\S+)?", script):
                spec = match.group(1)
                if spec is None or not re.fullmatch(r"@\d+\.\d+\.\d+", spec):
                    offenders.append(f"{workflow_name} job={job_key} step={step.get('name', '?')!r} spec={spec!r}")

        assert not offenders, (
            "These Railway CLI installs are not pinned to an exact version: "
            + "; ".join(offenders)
            + ".\nUse `npm install -g @railway/cli@X.Y.Z`. A dist-tag or range lets a CLI release "
            "change the 'Build Logs:' output the receipt steps grep for, breaking every deploy."
        )

    def test_all_three_installs_agree_on_the_version(self) -> None:
        """Three install steps deploy the SAME services; a skew between them is a bug.

        ci-cd.yml carries two (deploy-staging, deploy-production) and
        deploy-frontend-production.yml one, and the last two both push werco-frontend.
        Bumping one and forgetting another is the exact asymmetry that made 2026-08-20
        harder than it needed to be.
        """
        found = {}
        for workflow_name in DEPLOY_WORKFLOWS:
            for job_key, step in self._install_steps(workflow_name):
                for match in re.finditer(re.escape(RAILWAY_CLI_INSTALL) + r"@(\d+\.\d+\.\d+)", step.get("run") or ""):
                    found[f"{workflow_name}:{job_key}"] = match.group(1)

        assert len(found) == 3, f"expected exactly three pinned Railway CLI installs, found {found}"
        assert len(set(found.values())) == 1, (
            f"the Railway CLI pins have drifted apart: {found}. Bump all three together, and "
            "confirm the new CLI still prints 'Build Logs:' on a successful upload first."
        )


class TestDeployFailuresAreDiagnosable:
    """Every railway-deploying job must capture WHY it failed, and only when it failed.

    The 2026-08-20 post-mortem had three live hypotheses -- revoked token, plan/quota
    state, Railway-side incident -- and the workflows had discarded the evidence that
    separates them. The fix is a failure-path-only diagnostic; these tests hold it in
    place, on BOTH deploy paths, because fixing one and leaving its twin is how the
    asymmetry keeps recurring.
    """

    def test_the_diagnostics_script_exists_and_parses(self) -> None:
        assert RAILWAY_DIAGNOSTICS_SCRIPT.is_file(), (
            f"{RAILWAY_DIAGNOSTICS_SCRIPT} is referenced by the deploy workflows but missing. "
            "A deploy failure would go back to being undiagnosable."
        )
        result = subprocess.run(["bash", "-n", str(RAILWAY_DIAGNOSTICS_SCRIPT)], capture_output=True, timeout=15)
        assert (
            result.returncode == 0
        ), f"{RAILWAY_DIAGNOSTICS_SCRIPT} is not valid bash:\n{result.stderr.decode('utf-8', 'replace')}"

    def test_the_diagnostics_script_cannot_fail_a_job(self) -> None:
        """A diagnostic that can exit non-zero is a diagnostic that can change a verdict.

        Two properties: no ``set -e`` (a probe is EXPECTED to fail -- a project-scoped
        token cannot ``whoami`` -- and one failing must not abort the remaining probes),
        and an explicit ``exit 0`` so the script's status never depends on the last
        command that happened to run.
        """
        source = RAILWAY_DIAGNOSTICS_SCRIPT.read_text(encoding="utf-8")
        code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
        assert not re.search(r"^\s*set\s+-[a-z]*e", code, re.MULTILINE), (
            "the diagnostics script sets -e, so the first probe that fails (whoami always does "
            "under a project token) would abort every probe after it."
        )
        assert re.search(r"^\s*exit 0\s*$", code, re.MULTILINE), (
            "the diagnostics script must end with an explicit `exit 0`; otherwise its status is "
            "whatever the last command returned, and a diagnostic must never change an outcome."
        )

    def test_the_diagnostics_script_never_echoes_a_secret(self) -> None:
        """The repo is PUBLIC, so its Actions logs are world-readable.

        RAILWAY_TOKEN reaches the CLI through the environment and is never EXPANDED by
        the script body; RAILWAY_PROJECT_ID likewise. GitHub masks both as ``***``, but
        that masking is the second layer here, not the only one.

        The rule is deliberately about the expansion syntax (``$RAILWAY_TOKEN`` /
        ``${RAILWAY_TOKEN}``) rather than the bare word: naming the secret in prose is
        how the script's interpretation guide tells an operator WHICH repo secret to
        rotate, and a substring match would forbid saying so.
        """
        source = RAILWAY_DIAGNOSTICS_SCRIPT.read_text(encoding="utf-8")
        code = [line for line in source.splitlines() if not line.lstrip().startswith("#")]
        expansion = re.compile(r"\$\{?RAILWAY_(TOKEN|PROJECT_ID)\b")
        offenders = [line.strip() for line in code if expansion.search(line)]
        assert not offenders, (
            f"the diagnostics script expands a secret in executable code: {offenders}. "
            "Pass it to the CLI through the environment only -- never interpolate or print it."
        )

        # The redaction layer that keeps a login email / project UUID out of a public log.
        assert "redacted-email" in source and "redacted-uuid" in source, (
            "the diagnostics script lost its redaction of emails/UUIDs from CLI output. This "
            "repo is public; `railway whoami` prints a login email and `railway status` prints "
            "project and service UUIDs."
        )

    @pytest.mark.parametrize("workflow_name", DEPLOY_WORKFLOWS)
    def test_every_railway_job_runs_the_diagnostic_on_failure(self, workflow_name: str) -> None:
        workflow = _load_workflow(workflow_name)
        deploying_jobs = {job_key for job_key, _ in _railway_up_steps(workflow_name)}
        assert deploying_jobs, f"{workflow_name} no longer runs `railway up` at all -- was a job renamed?"

        for job_key in sorted(deploying_jobs):
            steps = (workflow.get("jobs") or {}).get(job_key, {}).get("steps") or []
            diagnostics = [s for s in steps if RAILWAY_DIAGNOSTICS_REF in (s.get("run") or "")]
            assert diagnostics, (
                f"{workflow_name} job {job_key} runs `railway up` but never runs "
                f"{RAILWAY_DIAGNOSTICS_REF}. A failure there would leave the same evidence-free "
                "log that made 2026-08-20 undiagnosable."
            )
            for step in diagnostics:
                condition = str(step.get("if") or "")
                assert "failure()" in condition, (
                    f"{workflow_name} job {job_key} step {step.get('name')!r} runs the diagnostic "
                    f"under if={condition!r}. It must be `failure()` -- diagnostics are for the "
                    "failure path only and must add no noise to a green deploy."
                )
                assert step.get("continue-on-error"), (
                    f"{workflow_name} job {job_key} step {step.get('name')!r} runs the diagnostic "
                    "without continue-on-error. A diagnostic must never be able to change the "
                    "job's PASS/FAIL outcome."
                )

    @pytest.mark.parametrize("workflow_name", DEPLOY_WORKFLOWS)
    def test_the_diagnostic_is_handed_every_teed_log_in_its_job(self, workflow_name: str) -> None:
        """A diagnostic that dumps only one service's log repeats the asymmetry inside a job.

        ci-cd.yml's deploy-production tees three (backend, frontend, worker). A failed
        receipt step skips the rest of the job, so the later logs are simply absent --
        the script reports a missing path rather than tripping over it, which is why
        passing all three is safe as well as necessary.
        """
        workflow = _load_workflow(workflow_name)
        for job_key, job in (workflow.get("jobs") or {}).items():
            steps = job.get("steps") or []
            teed = {
                log
                for step in steps
                for log in re.findall(r'tee "([^"]+)"', step.get("run") or "")
                if "railway up" in (step.get("run") or "")
            }
            if not teed:
                continue
            diagnostics = " ".join(s.get("run") or "" for s in steps if RAILWAY_DIAGNOSTICS_REF in (s.get("run") or ""))
            missing = sorted(log for log in teed if log not in diagnostics)
            assert not missing, (
                f"{workflow_name} job {job_key} tees {sorted(teed)} but its diagnostic step is not "
                f"handed {missing}. Those logs hold the CLI's error output and would go unread."
            )


class TestFrontendReleaseMarkerShipsWithTheArtifact:
    """Same two rules as backend/RELEASE, for the marker that reports the deployed SPA.

    Mirrors ``test_sentry_observability_config.py::TestReleaseStampShipsWithTheArtifact``
    -- the failure modes are identical and both are one well-meaning cleanup away.
    """

    def test_marker_is_not_gitignored(self) -> None:
        """``railway up`` honors .gitignore, so ignoring it silently stops it shipping."""
        result = _git("git", "check-ignore", FRONTEND_RELEASE_MARKER)
        if result.returncode not in (0, 1):  # pragma: no cover - no git metadata
            pytest.skip(f"git check-ignore could not answer (exit {result.returncode})")
        assert result.returncode == 1, (
            f"{FRONTEND_RELEASE_MARKER} is gitignored, so `railway up` will not upload it "
            "and the frontend release check can never pass."
        )

    def test_marker_is_never_committed(self) -> None:
        """A committed SHA would go stale and keep reporting a commit that is not running."""
        result = _git("git", "ls-files", "--error-unmatch", FRONTEND_RELEASE_MARKER)
        assert result.returncode != 0, (
            f"{FRONTEND_RELEASE_MARKER} is committed; it must stay a per-deploy artifact, "
            "or every build without a stamping step will advertise a stale commit."
        )

    @pytest.mark.parametrize("workflow_name,job_key", PRODUCTION_DEPLOY_JOBS)
    def test_stamp_is_written_before_the_frontend_upload(self, workflow_name: str, job_key: str) -> None:
        workflow = _load_workflow(workflow_name)
        job = (workflow.get("jobs") or {}).get(job_key)
        assert job is not None, f"{workflow_name} lost its {job_key!r} job -- was it renamed?"
        steps = job.get("steps") or []

        uploads = [
            i
            for i, s in enumerate(steps)
            if "railway up" in (s.get("run") or "") and "frontend" in (s.get("run") or "")
        ]
        assert uploads, f"{workflow_name} job {job_key} no longer uploads the frontend."
        stamps = [i for i, s in enumerate(steps) if FRONTEND_RELEASE_MARKER in (s.get("run") or "")]
        assert stamps, f"{workflow_name} job {job_key} uploads the frontend without stamping {FRONTEND_RELEASE_MARKER}."
        assert min(stamps) < min(uploads), (
            f"{workflow_name} job {job_key} stamps {FRONTEND_RELEASE_MARKER} at step {min(stamps)} "
            f"but uploads the frontend at step {min(uploads)} -- the stamp must precede the upload."
        )


def _classify_frontend_release(repo: Path, output: Path, *, event: str, before: str, head: str) -> bool:
    """Execute the actual workflow shell against isolated git fixtures, without a deploy."""
    workflow = _load_workflow('deploy-frontend-production.yml')
    step = next(step for step in workflow['jobs']['classify']['steps'] if step.get('id') == 'classify')
    result = subprocess.run(
        ['bash', '-e', '-o', 'pipefail', '-c', step['run']],
        cwd=repo,
        env={**os.environ, 'EVENT_NAME': event, 'BEFORE_SHA': before, 'HEAD_SHA': head, 'GITHUB_OUTPUT': str(output)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return output.read_text().strip() == 'standalone=true'


@pytest.fixture
def release_git_repo(tmp_path):
    """Only this temporary repository receives synthetic commits; the checkout is read-only."""
    repo = tmp_path / 'release-fixture'
    repo.mkdir()

    def git(*args):
        result = subprocess.run(
            [
                'git',
                '-c',
                'user.name=Release Fixture',
                '-c',
                'user.email=fixture@example.test',
                '-c',
                'commit.gpgsign=false',
                '-c',
                'core.hooksPath=/dev/null',
                *args,
            ],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return result.stdout.strip()

    git('init', '-q')
    scope = repo / '.github/scripts/worker_release_scope.py'
    scope.parent.mkdir(parents=True)
    scope.write_text((REPO_ROOT / '.github/scripts/worker_release_scope.py').read_text())
    for path in ('frontend/app.ts', 'backend/app.py'):
        file = repo / path
        file.parent.mkdir(exist_ok=True)
        file.write_text('initial\n')
    git('add', '.')
    git('commit', '-qm', 'initial fixture')
    return repo, git('rev-parse', 'HEAD'), git


class TestCoordinatedProductionReleaseOrdering:
    def test_backend_release_is_verified_before_frontend_or_worker_upload(self):
        steps = _load_workflow('ci-cd.yml')['jobs']['deploy-production']['steps']
        backend_upload = next(
            i for i, step in enumerate(steps) if 'railway up --service werco-api ' in step.get('run', '')
        )
        receipt = next(
            i
            for i, step in enumerate(steps)
            if 'grep -q "Build Logs:"' in step.get('run', '') and 'deploy-backend.log' in step.get('run', '')
        )
        backend_gate = next(
            i
            for i, step in enumerate(steps)
            if 'verify_release.py' in step.get('run', '') and '--label backend' in step['run']
        )
        dependent_uploads = [
            i
            for i, step in enumerate(steps)
            if 'railway up' in step.get('run', '')
            and ('--service werco-frontend ' in step['run'] or '--service werco-worker ' in step['run'])
        ]
        assert dependent_uploads
        assert backend_upload < receipt < backend_gate < min(dependent_uploads)
        gate = steps[backend_gate]
        assert not gate.get('continue-on-error')
        release_guard = "steps.release_head.outputs.current == 'true'"
        assert gate.get('if') == release_guard
        assert all(steps[i].get('if', '').startswith(release_guard) for i in dependent_uploads)
        assert '/health/detailed' in gate['run']
        assert '--json-path checks.application.release' in gate['run']
        assert '--expect "${GITHUB_SHA}"' in gate['run']
        assert gate['env']['PRODUCTION_API_URL'] == '${{ vars.PRODUCTION_API_URL }}'

    def test_frontend_upload_requires_classification_with_complete_push_history(self):
        workflow = _load_workflow('deploy-frontend-production.yml')
        job = workflow['jobs']['deploy-frontend']
        assert job['needs'] == 'classify'
        assert job['if'] == "github.ref == 'refs/heads/main' && needs.classify.outputs.standalone == 'true'"
        classify = workflow['jobs']['classify']
        assert classify['outputs']['standalone'] == '${{ steps.classify.outputs.standalone }}'
        checkout = next(step for step in classify['steps'] if step.get('uses', '').startswith('actions/checkout@'))
        assert checkout['with']['fetch-depth'] == 0
        step = next(step for step in classify['steps'] if step.get('id') == 'classify')
        assert step['env'] == {
            'EVENT_NAME': '${{ github.event_name }}',
            'BEFORE_SHA': '${{ github.event.before }}',
            'HEAD_SHA': '${{ github.sha }}',
        }

    @pytest.mark.parametrize(
        'change,expected',
        [
            ('frontend', True),
            ('mixed', False),
            ('delete_backend', False),
            ('rename_backend', False),
            ('worker_runtime', False),
            ('worker_build', False),
            ('worker_lock', False),
            ('quote_ui', True),
        ],
    )
    def test_classifies_backend_edits_deletions_and_renames(self, release_git_repo, tmp_path, change, expected):
        repo, before, git = release_git_repo
        (repo / 'frontend/app.ts').write_text('new frontend\n')
        backend = repo / 'backend/app.py'
        if change == 'mixed':
            backend.write_text('new endpoint\n')
        elif change == 'delete_backend':
            backend.unlink()
        elif change == 'rename_backend':
            backend.rename(repo / 'frontend/archived.py')
        elif change in ('worker_runtime', 'worker_build', 'worker_lock', 'quote_ui'):
            path = {
                'worker_runtime': 'backend/app/core/worker_runtime.py',
                'worker_build': 'backend/Dockerfile.worker',
                'worker_lock': 'backend/requirements.lock',
                'quote_ui': 'frontend/src/features/fabrication-quote/fabrication-quote.css',
            }[change]
            file = repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('synthetic change\n')
        git('add', '-A')
        git('commit', '-qm', 'release changes')
        assert (
            _classify_frontend_release(
                repo, tmp_path / 'output', event='push', before=before, head=git('rev-parse', 'HEAD')
            )
            is expected
        )

    def test_compares_the_entire_push_not_only_the_latest_frontend_commit(self, release_git_repo, tmp_path):
        repo, before, git = release_git_repo
        (repo / 'backend/app.py').write_text('new backend endpoint\n')
        git('add', '-A')
        git('commit', '-qm', 'backend fixture change')
        (repo / 'frontend/app.ts').write_text('dependent frontend\n')
        git('add', '-A')
        git('commit', '-qm', 'frontend fixture change')
        assert not _classify_frontend_release(
            repo, tmp_path / 'output', event='push', before=before, head=git('rev-parse', 'HEAD')
        )

    @pytest.mark.parametrize('before', ['', '0' * 40, 'f' * 40, 'not-a-commit'])
    def test_unknown_push_base_defers_to_full_pipeline(self, release_git_repo, tmp_path, before):
        repo, head, _ = release_git_repo
        assert not _classify_frontend_release(repo, tmp_path / 'output', event='push', before=before, head=head)

    def test_unknown_head_defers_to_full_pipeline(self, release_git_repo, tmp_path):
        repo, before, _ = release_git_repo
        assert not _classify_frontend_release(repo, tmp_path / 'output', event='push', before=before, head='f' * 40)

    def test_explicit_manual_frontend_release_remains_available(self, release_git_repo, tmp_path):
        repo, _, _ = release_git_repo
        assert _classify_frontend_release(repo, tmp_path / 'output', event='workflow_dispatch', before='', head='')


REQUIRED_BACKEND_TESTS_NAME = "Backend Tests"
# PR runs share a group keyed on the PR number. Non-PR runs must use a unique
# key: GitHub cancels an older queued run when a newer run joins the same
# group, even when cancel-in-progress is false. github.ref is not unique.
CONCURRENCY_GROUP = "${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}"
CONCURRENCY_CANCEL = "${{ github.event_name == 'pull_request' }}"


class TestBackendTestsAggregatorKeepsTheRequiredCheckName:
    """Sharding must not rename the required `Backend Tests` context.

    Branch protection on main requires that exact name. Shard jobs use a
    different name. The aggregator always runs, waits for every shard, and
    fails unless every shard succeeded. `build` depends on the aggregator.
    """

    def test_required_check_name_is_the_aggregator(self) -> None:
        jobs = _load_workflow("ci-cd.yml")["jobs"]
        aggregator = jobs["backend-test"]
        assert aggregator["name"] == REQUIRED_BACKEND_TESTS_NAME
        shard_name = jobs[BACKEND_PYTEST_JOB]["name"]
        assert shard_name != REQUIRED_BACKEND_TESTS_NAME
        assert "shard" in shard_name.lower()

    def test_aggregator_always_runs_and_needs_every_shard(self) -> None:
        aggregator = _load_workflow("ci-cd.yml")["jobs"]["backend-test"]
        assert aggregator.get("if") == "always()"
        needs = aggregator.get("needs")
        needs = [needs] if isinstance(needs, str) else list(needs or [])
        assert BACKEND_PYTEST_JOB in needs

    def test_aggregator_fails_unless_every_shard_succeeded(self) -> None:
        steps = _load_workflow("ci-cd.yml")["jobs"]["backend-test"]["steps"]
        scripts = "\n".join(step.get("run") or "" for step in steps)
        assert "needs.backend-test-shard.result" in scripts
        assert '!= "success"' in scripts or "!= 'success'" in scripts
        assert "exit 1" in scripts

    def test_aggregator_checks_out_before_any_backend_run_step(self) -> None:
        job = _load_workflow("ci-cd.yml")["jobs"]["backend-test"]
        working_directory = ((job.get("defaults") or {}).get("run") or {}).get("working-directory")
        assert working_directory == "./backend"
        steps = job["steps"]
        checkout_index = next(
            (index for index, step in enumerate(steps) if (step.get("uses") or "").startswith("actions/checkout@")),
            None,
        )
        assert checkout_index == 0, (
            "Backend Tests aggregator must check out before any run step: "
            "defaults.run.working-directory is ./backend, which does not exist on a fresh runner."
        )

    def test_aggregator_enforces_the_pytest_ini_floor_on_combined_coverage(self) -> None:
        steps = _load_workflow("ci-cd.yml")["jobs"]["backend-test"]["steps"]
        scripts = "\n".join(step.get("run") or "" for step in steps)
        assert "enforce_backend_coverage.py" in scripts
        source = (REPO_ROOT / ".github" / "scripts" / "enforce_backend_coverage.py").read_text(encoding="utf-8")
        assert "--cov-fail-under" in source
        assert "pytest.ini" in source

    def test_build_depends_on_the_aggregator(self) -> None:
        needs = _load_workflow("ci-cd.yml")["jobs"]["build"].get("needs")
        needs = [needs] if isinstance(needs, str) else list(needs or [])
        assert "backend-test" in needs
        assert BACKEND_PYTEST_JOB not in needs

    def test_shards_cover_the_full_suite_without_overlap(self) -> None:
        from scripts.pytest_shard import parse_collected_nodeids, select_shard

        collected = parse_collected_nodeids(
            "tests/test_a.py::test_one\n"
            "tests/test_a.py::test_two\n"
            "tests/test_b.py::TestB::test_three\n"
            "3 tests collected in 0.01s\n"
        )
        assert collected == [
            "tests/test_a.py::test_one",
            "tests/test_a.py::test_two",
            "tests/test_b.py::TestB::test_three",
        ]
        shards = [select_shard(collected, index, 2) for index in range(2)]
        assert sorted(nodeid for shard in shards for nodeid in shard) == sorted(collected)
        assert set(shards[0]).isdisjoint(shards[1])

    def test_shard_coverage_artifact_includes_the_hidden_dot_coverage_file(self) -> None:
        steps = _load_workflow("ci-cd.yml")["jobs"][BACKEND_PYTEST_JOB]["steps"]
        upload = next(
            (step for step in steps if (step.get("uses") or "").startswith("actions/upload-artifact@")),
            None,
        )
        assert upload is not None, "backend-test-shard must upload its .coverage data"
        with_block = upload.get("with") or {}
        assert with_block.get("path") == "backend/.coverage"
        assert with_block.get("include-hidden-files") is True
        assert with_block.get("if-no-files-found") == "error"


class TestWorkflowConcurrencyCancelsOnlyPullRequests:
    @pytest.mark.parametrize("workflow_name", GATE_WORKFLOWS)
    def test_concurrency_groups_pr_runs_and_isolates_non_pr_runs(self, workflow_name: str) -> None:
        concurrency = _load_workflow(workflow_name).get("concurrency") or {}
        group = concurrency.get("group")
        assert group == CONCURRENCY_GROUP
        assert "github.event.pull_request.number" in group
        assert "github.run_id" in group
        assert "github.ref" not in group
        assert concurrency.get("cancel-in-progress") == CONCURRENCY_CANCEL


class TestCodecovUploadsAreGone:
    @pytest.mark.parametrize("workflow_name", sorted(path.name for path in WORKFLOWS_DIR.glob("*.yml")))
    def test_no_workflow_uploads_to_codecov(self, workflow_name: str) -> None:
        source = (WORKFLOWS_DIR / workflow_name).read_text(encoding="utf-8")
        assert "codecov" not in source.lower()


class TestPrCheckNoLongerDuplicatesFrontendGates:
    def test_pr_check_has_no_frontend_checks_job(self) -> None:
        jobs = _load_workflow("pr-check.yml").get("jobs") or {}
        assert "frontend-checks" not in jobs
        source = (WORKFLOWS_DIR / "pr-check.yml").read_text(encoding="utf-8")
        assert "Frontend Checks" not in source

    def test_frontend_tests_runs_the_production_build(self) -> None:
        steps = _load_workflow("ci-cd.yml")["jobs"]["frontend-test"]["steps"]
        runs = [step.get("run") or "" for step in steps]
        assert any(run.strip() == "npm run build" for run in runs)
        assert any("npm test" in run for run in runs)
