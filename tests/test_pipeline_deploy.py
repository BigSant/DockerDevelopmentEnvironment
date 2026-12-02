"""make pipeline-deploy: the CI deploy step, with git fixtures and a fake `make` (no Docker).

The fixture build roots have commits whose env/prod.env.example and config/mark carry their name. The
fake make logs the checkout it sees (commit subject, config, env file) and keeps setup's deploy history
(.generated/release/<env>/deployments.json) with setup's rollback rule. FAIL=<step> makes one step fail:
release, deploy-images, deploy (before the rsync, nothing recorded), after-rsync (recorded as failed).
Every run has the required Deployment variables (values containing VALUE, which no output may show):
Bitbucket's as process environment, GitHub's as the JSON of toJSON(secrets) / toJSON(vars).
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "docker")]
from project_env_files import parse_dotenv
from project_env_files import deployment_variables

FAKE_MAKE = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
options = dict(arg.split('=', 1) for arg in args[1:] if '=' in arg)
environment = options['ENV']
git = lambda *command: subprocess.run(['git', *command], capture_output=True, text=True).stdout.strip()
marks = [line[5:] for line in Path(f'env/{environment}.env').read_text().splitlines() if line.startswith('MARK=')]
with open(os.environ['MAKE_LOG'], 'a') as log:
    log.write(f"make {' '.join(args)} | head={git('log', '-1', '--format=%s')} "
              f"config={Path('config/mark').read_text().strip()} env={marks[-1] if marks else ''}\n")
with open(os.environ['MAKE_LOG'] + '.env', 'a') as log:
    keys = os.environ.get('LOG_KEYS', 'DOCKER_HOST MAKEFLAGS MAKELEVEL SETUP_DIRECTORY').split()
    log.write(json.dumps({key: os.environ.get(key) for key in keys}) + '\n')
target, fail = args[0], os.environ.get('FAIL', '')
if fail == target:
    print(f'fake make: {target} failed', file=sys.stderr)
    sys.exit(2)
if target != 'deploy':
    sys.exit(0)
history = Path(f'.generated/release/{environment}/deployments.json')
entries = json.loads(history.read_text()) if history.is_file() else []
if options.get('rollback') == '1' and options.get('to'):
    done = [e for e in entries if not e.get('failed') and e['commit'] == options['to']]
    entry = {'ref': done[-1]['ref'], 'commit': done[-1]['commit'], 'rollback': True}
elif options.get('rollback') == '1':
    done = [e for e in entries[:-1] if not e.get('failed') and e['commit'] != entries[-1]['commit']]
    entry = {'ref': done[-1]['ref'], 'commit': done[-1]['commit'], 'rollback': True}
else:
    separate = Path('public/.git').exists()
    commit = git('-C', 'public', 'rev-parse', options['ref'] + '^{commit}') if separate else git('rev-parse', 'HEAD')
    entry = {'ref': options['ref'], 'commit': os.environ.get('FAKE_DEPLOYED') or commit, 'rollback': False}
if os.environ.get('FAKE_MIGRATIONS'):
    entry['migrations'] = os.environ['FAKE_MIGRATIONS'].split()
if fail == 'after-rsync':
    entry['failed'] = 'after-rsync'
history.parent.mkdir(parents=True, exist_ok=True)
history.write_text(json.dumps(entries + [entry]))
sys.exit(3 if fail == 'after-rsync' else 0)
'''

REQUIRED = {"DATABASE_PASSWORD": "db-VALUE-1", "DATABASE_ROOT_PASSWORD": "root-VALUE-2",
            "MEILISEARCH_MASTER_KEY": "meili-VALUE-3", "METRICS_TOKEN": "metrics-VALUE-4",
            "HTPASSWD_WEB": "web:VALUE-5", "HTPASSWD_API": "api:VALUE-6"}
COMMON = """\
PROJECT_NAME=fixture
PROFILE=
SERVICES=metrics
DEPLOY_REQUIRED_VARIABLES="MEILISEARCH_MASTER_KEY HTPASSWD_WEB HTPASSWD_API"
DEPLOY_OPTIONAL_VARIABLES=HTPASSWD_BUILDER
DEPLOY_PLAIN_VARIABLES=GRAFANA_BASE_URL
APP_ENVIRONMENT="
  ERP_API_KEY GRAFANA_TOKEN
  GRAFANA_BASE_URL LLM_MODEL
"
LLM_MODEL=claude
"""


def git(directory, *args):
    result = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True)
    if result.returncode:
        # CalledProcessError's message leaves out git's own; CI then shows only the exit status.
        raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout, result.stderr) from \
            RuntimeError(f"git {' '.join(args)} in {directory}: {result.stderr.strip()[-800:] or '(no stderr)'}")
    return result.stdout.strip()


class Fixture(unittest.TestCase):
    rerun = "run the pipeline on commit {commit}"

    def ci_environment(self):
        """The provider's own variables and the secrets, as a Bitbucket deployment step has them."""
        return {"BITBUCKET_DEPLOYMENT_ENVIRONMENT": "production", "BITBUCKET_COMMIT": self.pipeline_commit, **self.secrets}

    def setUp(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="pipeline-", dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        (self.work / "bin").mkdir()
        (self.work / "bin/make").write_text(FAKE_MAKE)
        (self.work / "bin/make").chmod(0o755)
        self.log = self.work / "make.log"

    def repository(self, name, commits):
        """A bare origin with one commit per (subject, {path: text}); returns {subject: commit}."""
        origin = self.work / f"{name}.git"
        seed = self.work / f"{name}-seed"
        git(self.work, "init", "-q", "--bare", str(origin))
        git(self.work, "init", "-q", str(seed))
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false"),
                           ("tag.gpgsign", "false")):
            git(seed, "config", key, value)
        made = {}
        for subject, files in commits:
            for path, text in files.items():
                (seed / path).parent.mkdir(parents=True, exist_ok=True)
                (seed / path).write_text(text)
            git(seed, "add", "-A")
            git(seed, "commit", "-q", "-m", subject)
            git(seed, "tag", subject.lower())
            made[subject] = git(seed, "rev-parse", "HEAD")
        git(seed, "push", "-q", "--tags", str(origin), "HEAD:refs/heads/master")
        return origin, made

    def run_step(self, expected, environment="local", action="pipeline-deploy", **variables):
        self.log.write_text("")
        env = {"PATH": f"{self.work / 'bin'}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", str(self.work)),
               "MAKE_LOG": str(self.log), **self.ci_environment()}
        for key, value in variables.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        result = subprocess.run([sys.executable, str(ROOT / "docker/project.py"), "--docker-directory", str(self.app),
                                 "--project-directory", str(self.app.parent), "--env", environment, action],
                                env=env, capture_output=True, text=True)
        self.output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, self.report())
        self.assertNotIn("VALUE", self.output)
        return self.output

    def report(self):
        return f"output:\n{self.output}\nmake log:\n{self.log.read_text()}"

    def make_log(self):
        return self.log.read_text()

    def assert_log(self, text):
        self.assertIn(text, self.make_log(), self.report())

    def assert_out(self, text):
        self.assertIn(text, self.output, self.report())

    def assert_root(self, name):
        head = git(self.app, "log", "-1", "--format=%s")
        env = parse_dotenv((self.app / "env/prod.env").read_text())
        self.assertEqual((head, env.get("MARK")), (name, name), self.report())


class OneRepositoryTest(Fixture):
    """alpha.local's layout: the code is part of the environment repository; deploys go to this host."""

    def setUp(self):
        super().setUp()
        example = "MARK={0}\nDEPLOY_CONTEXT=default\nDEPLOY_SSH=\nDEPLOY_PATH=/srv/fixture\n"
        commits = [(name, {"env/common.env": COMMON, "env/prod.env.example": example.format(name),
                           "config/mark": f"{name}\n", "public/index.php": f"<?php // {name}\n"}) for name in "ABC"]
        # D needs a newer setup; E adds a required Deployment variable.
        commits.append(("D", {"env/common.env": COMMON + "SETUP_MIN_VERSION=99.0.0\n", "env/prod.env.example": example.format("D"),
                              "config/mark": "D\n"}))
        commits.append(("E", {"env/common.env": COMMON.replace("HTPASSWD_API", "HTPASSWD_API NEW_SECRET"),
                              "env/prod.env.example": example.format("E"), "config/mark": "E\n"}))
        # F has an env file the reader refuses.
        commits.append(("F", {"env/common.env": COMMON, "env/prod.env.example": "MARK=F\nBROKEN='open\n", "config/mark": "F\n"}))
        # G leaves the deploy target to the server (target.env).
        commits.append(("G", {"env/common.env": COMMON, "env/prod.env.example": "MARK=G\n", "config/mark": "G\n"}))
        origin, self.commits = self.repository("environment", commits)
        self.app = self.work / "root/app"
        git(self.work, "clone", "-q", "--no-hardlinks", str(origin), str(self.app))
        git(self.app, "checkout", "-q", "--detach", self.commits["A"])
        # As the first deploy by hand leaves it.
        (self.app / "env/prod.env").write_text((self.app / "env/prod.env.example").read_text())
        self.pipeline_commit = self.commits["C"]
        self.secrets = dict(REQUIRED)

    def test_deploys_rolls_back_and_restores_the_live_checkout(self):
        c = self.commits
        self.run_step(64, ROLLBACK="yes")
        self.assert_out("No earlier completed deploy")
        self.assert_root("A")

        self.run_step(0, REF=c["A"])
        self.assert_log(f"make deploy ENV=prod ref={c['A']} backup=0 | head=A config=A env=A")
        env = parse_dotenv((self.app / "env/prod.env").read_text())
        self.assertEqual((env["APP_UID"], env["APP_GID"]), (str(os.getuid()), str(os.getgid())))
        self.run_step(0, APP_REF=c["B"])
        self.assert_log("head=B config=B env=B")
        self.run_step(0, BACKUP="yes")
        self.assert_log(f"make deploy ENV=prod ref={c['C']} backup=1 | head=C config=C env=C")
        self.assert_root("C")

        # rollback runs the previous release with its own config
        self.run_step(0, ROLLBACK="yes")
        self.assert_log("make deploy ENV=prod rollback=1 | head=B config=B env=B")
        self.assert_root("B")

        # failed after the rsync: the config returns to the live commit
        self.run_step(3, FAIL="after-rsync")
        self.assert_log(f"make deploy ENV=prod ref={c['C']} backup=0 | head=C config=C env=C")
        self.assert_out("back at the previously live commit")
        self.assert_root("B")

        # rollback after a failed deploy returns to the last completed release
        self.run_step(0, ROLLBACK="yes")
        self.assert_log("rollback=1 | head=B config=B env=B")
        self.assert_root("B")

        # failed before the rsync (nothing recorded)
        self.run_step(2, FAIL="deploy", REF=c["A"])
        self.assert_root("B")

        # failed release with IMAGES=yes: images untouched, config restored
        self.run_step(2, FAIL="release", IMAGES="yes")
        self.assert_log("make release ENV=prod | head=C config=C env=C")
        self.assertNotIn("deploy-images", self.make_log())
        self.assert_root("B")

        # failed after the images restarted: no automatic undo, the way back is printed
        self.run_step(2, FAIL="deploy", IMAGES="yes")
        self.assert_log("make deploy-images ENV=prod transfer=0 | head=C config=C env=C")
        self.assert_out(f"REF={c['B']} IMAGES=yes")
        self.assert_root("C")

        self.run_step(64, REF="no-such-ref")
        self.assert_out("Unknown ref no-such-ref")
        self.assert_root("C")

    def test_required_variables_missing_nothing_runs_and_the_names_are_given(self):
        self.run_step(64, DATABASE_ROOT_PASSWORD="", HTPASSWD_API=None)
        self.assert_out("Deployment variables missing or empty (Repository settings -> Deployments -> production): "
                        "DATABASE_ROOT_PASSWORD HTPASSWD_API")
        self.assert_out("make deploy-variables ENV=prod")
        self.assertEqual(self.make_log(), "")
        self.assert_root("A")
        self.run_step(64, ROLLBACK="yes", MEILISEARCH_MASTER_KEY="")
        self.assert_out("production): MEILISEARCH_MASTER_KEY")
        self.assertEqual(self.make_log(), "")

    def test_optional_variables_empty_warn_and_the_deploy_runs(self):
        self.run_step(0, ERP_API_KEY="", GRAFANA_TOKEN="")
        warning = next(line for line in self.output.splitlines() if line.startswith("Warning: empty Deployment variables"))
        self.assertEqual(warning.rsplit(":", 1)[1].split(),
                         ["DATABASE_MONITOR_PASSWORD", "METRICS_HTPASSWD", "HTPASSWD_BUILDER", "ERP_API_KEY", "GRAFANA_TOKEN", "GRAFANA_BASE_URL"])
        self.assert_log(f"make deploy ENV=prod ref={self.commits['C']} backup=0 | head=C config=C env=C")
        every = {name: "set-VALUE" for name in deployment_variables(self.app, "prod")}
        self.run_step(0, **every)
        self.assertNotIn("Warning", self.output)
        self.assert_root("C")

    def test_the_deployed_commits_own_lists_and_setup_version_are_checked_after_checkout(self):
        self.run_step(64, REF=self.commits["E"])
        self.assert_out("production): NEW_SECRET")
        self.assert_out(f"Nothing was deployed: the build root is back at the previously live commit {self.commits['A']}")
        self.assertEqual(self.make_log(), "")
        self.assert_root("A")
        self.run_step(64, REF=self.commits["D"])
        self.assert_out("This project needs setup 99.0.0 or newer")
        self.assert_out("Update setup to v99.0.0 or newer first")  # not a setup-server worker: no self-update
        self.assertEqual(self.make_log(), "")
        self.assert_root("A")
        # On a worker a new MAJOR stays a person's decision; a restarted step does not loop.
        self.run_step(64, REF=self.commits["D"], SETUP_SERVER_ROOT=str(self.work), SETUP_SELF_UPDATED="v2.7.0")
        self.assert_out("setup was updated to v2.7.0 for this deploy already and is still too old")
        self.assert_root("A")
        self.run_step(1, REF=self.commits["F"])
        self.assert_out("env/prod.env.example:2: BROKEN has no closing single quote")
        self.assert_out("Nothing was deployed: the build root is back")
        self.assert_root("A")

    def test_the_server_registers_the_deploy_target(self):
        target = self.work / "root/target.env"
        target.write_text("DEPLOY_CONTEXT=default\nDEPLOY_SSH=\nDEPLOY_PATH=/srv/registered\nAPP_UID=4242\nAPP_GID=4243\n")
        self.run_step(0, REF=self.commits["G"], IMAGES="yes")
        env = parse_dotenv((self.app / "env/prod.env").read_text())
        self.assertEqual({key: env[key] for key in ("DEPLOY_CONTEXT", "DEPLOY_PATH", "APP_UID", "APP_GID")},
                         {"DEPLOY_CONTEXT": "default", "DEPLOY_PATH": "/srv/registered", "APP_UID": "4242", "APP_GID": "4243"})
        self.assert_log("make deploy-images ENV=prod transfer=0")
        self.assert_root("G")
        # An example that still names the target is refused: one owner only.
        self.run_step(64, REF=self.commits["A"])
        self.assert_out("env/prod.env.example sets DEPLOY_CONTEXT DEPLOY_SSH DEPLOY_PATH, but the deploy target is the server's")
        self.assert_root("G")
        target.write_text("DEPLOY_PATH=/srv/x\nDATABASE_PASSWORD=no\n")
        self.run_step(64, REF=self.commits["G"])  # checked before anything changes
        self.assert_out("holds only DEPLOY_CONTEXT DEPLOY_SSH DEPLOY_PATH APP_UID APP_GID")
        # target.prod.env sends prod elsewhere than the build root's shared target.env.
        target.write_text("DEPLOY_CONTEXT=default\nDEPLOY_SSH=\nDEPLOY_PATH=/srv/registered\nAPP_UID=4242\nAPP_GID=4243\n")
        (self.work / "root/target.prod.env").write_text("DEPLOY_CONTEXT=shop-live\nDEPLOY_SSH=user@shop\n"
                                                        "DEPLOY_PATH=/home/user/shop\nAPP_UID=1012\nAPP_GID=1013\n")
        self.run_step(0, REF=self.commits["G"], IMAGES="yes")
        env = parse_dotenv((self.app / "env/prod.env").read_text())
        self.assertEqual((env["DEPLOY_CONTEXT"], env["DEPLOY_PATH"], env["APP_UID"]), ("shop-live", "/home/user/shop", "1012"))
        self.assert_log("make deploy-images ENV=prod |")
        (self.work / "root/target.prod.env").unlink()
        target.unlink()
        self.run_step(64, REF=self.commits["G"])
        self.assert_out("No deploy target:")
        self.assert_root("G")

    def test_a_files_target_gets_the_code_without_containers_or_a_database(self):
        # setup-server's files:ssh:// target: no Docker context, no account ids.
        (self.work / "root/target.env").write_text("DEPLOY_MODE=files\nDEPLOY_SSH=shop@client.example\nDEPLOY_PATH=/var/www/shop\n")
        self.run_step(0, REF=self.commits["G"], IMAGES="yes", BACKUP="yes", CRON="yes",
                      DATABASE_PASSWORD="", DATABASE_ROOT_PASSWORD="")
        env = parse_dotenv((self.app / "env/prod.env").read_text())
        self.assertEqual({key: env.get(key) for key in ("DEPLOY_MODE", "DEPLOY_SSH", "DEPLOY_PATH", "DEPLOY_CONTEXT", "APP_UID")},
                         {"DEPLOY_MODE": "files", "DEPLOY_SSH": "shop@client.example", "DEPLOY_PATH": "/var/www/shop",
                          "DEPLOY_CONTEXT": None, "APP_UID": None})
        self.assertEqual([line.split(" |")[0] for line in self.make_log().splitlines()],
                         ["make release ENV=prod", f"make deploy ENV=prod ref={self.commits['G']} backup=0"],
                         "the release images stay here for the build; no deploy-images, no cron-reload")
        self.assert_out("Note: BACKUP=yes skipped: files deploy target: no database managed here")
        self.assert_out("Note: CRON skipped")
        self.assert_out("no make deploy-images")
        self.assertNotIn("DATABASE_PASSWORD", self.output, "setup's database secrets are none of a files target's")
        self.assert_root("G")
        self.assertNotIn("DATABASE_ROOT_PASSWORD", deployment_variables(self.app, "prod"))
        self.assertIn("HTPASSWD_API", deployment_variables(self.app, "prod"), "the project's own lists stay required")

    def test_the_checkout_follows_what_setup_deployed(self):
        self.run_step(0, FAKE_DEPLOYED=self.commits["B"])
        self.assert_out(f"Warning: setup deployed {self.commits['B']}, not {self.commits['C']}; the build root follows it.")
        self.assert_root("B")

    def test_steps_run_with_this_setup_and_without_the_callers_make_and_docker_settings(self):
        self.run_step(0, DOCKER_HOST="tcp://localhost:2375", MAKEFLAGS="ref=elsewhere", MAKELEVEL="1")
        recorded = json.loads(Path(f"{self.log}.env").read_text().splitlines()[-1])
        self.assertEqual(recorded, {"DOCKER_HOST": None, "MAKEFLAGS": None, "MAKELEVEL": None, "SETUP_DIRECTORY": str(ROOT)})

    def test_refuses_outside_a_deployment_step_and_conflicting_settings(self):
        for variables, message in [({"BITBUCKET_DEPLOYMENT_ENVIRONMENT": "test"}, "Run this from a Staging or Production"),
                                   ({"BITBUCKET_DEPLOYMENT_ENVIRONMENT": None}, "BITBUCKET_DEPLOYMENT_ENVIRONMENT is not set"),
                                   ({"REF": "a", "APP_REF": "b"}, "REF, APP_REF name different refs"),
                                   ({"IMAGES": "maybe"}, "IMAGES must be yes, no or auto"),
                                   ({"CRON": "maybe"}, "CRON must be yes, no or auto"),
                                   ({"BACKUP": "auto"}, "BACKUP must be yes or no")]:
            self.run_step(64, **variables)
            self.assert_out(message)
            self.assert_out("Nothing was changed.")
        self.run_step(64, environment="stage")
        self.assert_out("ENV=stage does not match the Bitbucket deployment environment production")
        # A deployment environment with another name needs ENV.
        self.run_step(0, environment="prod", BITBUCKET_DEPLOYMENT_ENVIRONMENT="production-eu")
        self.assert_log(f"make deploy ENV=prod ref={self.commits['C']} backup=0")
        self.assert_root("C")


class SeparateCodeRepositoryTest(Fixture):
    """The beta shop's layout: the shop is its own repository in app/public; the target is another host."""

    def setUp(self):
        super().setUp()
        common = "PROJECT_NAME=shop\nPROFILE=prestashop\nPS_VERSION=9.0.2\nSERVICES=pma\n"
        example = "MARK={0}\nAPP_UID=1012\nAPP_GID=1013\nDEPLOY_CONTEXT=shop-prod\nDEPLOY_SSH=user@shop\nDEPLOY_PATH=/home/user/shop\n"
        # The project's own pipeline file declares MEDIA_VERSION: its scripts get it.
        pipelines = ("pipelines:\n  custom:\n    deploy-production:\n      - variables:\n          - name: REF\n"
                     "          - name: MEDIA_VERSION\n            default: \"auto\"\n")
        origin, self.environments = self.repository("environment", [
            (name, {"env/common.env": common, "env/prod.env.example": example.format(name), "config/mark": f"{name}\n",
                    "bitbucket-pipelines.yml": pipelines})
            for name in ("E1", "E2")])
        shop, self.shop = self.repository("shop", [(name, {"index.php": f"<?php // {name}\n"}) for name in ("V1", "V2")])
        self.app = self.work / "root/app"
        git(self.work, "clone", "-q", "--no-hardlinks", str(origin), str(self.app))
        git(self.app, "checkout", "-q", "--detach", self.environments["E1"])
        (self.app / "env/prod.env").write_text((self.app / "env/prod.env.example").read_text())
        git(self.work, "clone", "-q", "--no-hardlinks", str(shop), str(self.app / "public"))
        git(self.app / "public", "checkout", "-q", "--detach", self.shop["V1"])
        self.pipeline_commit = self.environments["E2"]
        self.secrets = {"DATABASE_PASSWORD": "db-VALUE-1", "DATABASE_ROOT_PASSWORD": "root-VALUE-2",
                        **{name: f"{name}-VALUE" for name in ("PS_COOKIE_KEY", "PS_COOKIE_IV", "PS_NEW_COOKIE_KEY",
                                                              "PS_SECRET", "PS_API_PRIVATE_KEY", "PS_API_PUBLIC_KEY")}}

    def test_the_environment_follows_the_pipeline_commit_and_the_shop_ref_is_deployed(self):
        self.run_step(64, SHOP_REF="v2", PS_API_PUBLIC_KEY="", PS_SECRET=None)
        self.assert_out("production): PS_SECRET PS_API_PUBLIC_KEY")
        self.run_step(64, SHOP_REF="nope")
        self.assert_out("Unknown ref nope in the code repository app/public")
        self.assert_root("E1")

        self.run_step(0, SHOP_REF="v1", IMAGES="yes")
        self.assert_log("make release ENV=prod | head=E2 config=E2 env=E2")
        self.assert_log("make deploy-images ENV=prod | head=E2")
        self.assert_log("make deploy ENV=prod ref=v1 backup=0 | head=E2 config=E2 env=E2")
        self.assert_root("E2")
        # The example names the hosting account; nothing is added for a remote target.
        self.assertEqual((self.app / "env/prod.env").read_text(), (self.app / "env/prod.env.example").read_text())
        self.assertEqual(git(self.app / "public", "rev-parse", "HEAD"), self.shop["V1"])

        self.run_step(0, REF="v2")
        self.assert_log("make deploy ENV=prod ref=v2 backup=0")
        self.run_step(0, ROLLBACK="yes")
        self.assert_log("make deploy ENV=prod rollback=1 | head=E2")
        history = json.loads((self.app / ".generated/release/prod/deployments.json").read_text())
        self.assertEqual(history[-1]["commit"], self.shop["V1"])
        # No REF: the tip of the shop's deploy branch (origin/HEAD), logged with its commit.
        self.run_step(0)
        self.assert_out(f"REF is empty: the tip of master in the shop repository, {self.shop['V2'][:12]}")
        self.assert_log(f"make deploy ENV=prod ref={self.shop['V2']} backup=0 | head=E2")
        # DEPLOY_BRANCH names another branch: a missing one is refused before anything changes.
        common = self.app / "env/common.env"
        common.write_text(common.read_text() + "DEPLOY_BRANCH=release\n")
        self.run_step(64)
        self.assert_out("the shop repository has no branch origin/release (DEPLOY_BRANCH)")
        git(self.app, "checkout", "-q", "--", "env/common.env")

    def test_project_variables_go_to_make_deploy_and_retired_switches_are_ignored(self):
        # MEDIA_VERSION is the project's own (its pipeline file declares it); CACHE and SCRIPTS are setup's old ones.
        self.run_step(0, REF="v1", MEDIA_VERSION="yes", CACHE="yes", SCRIPTS="reindex", OTHER="not declared")
        self.assert_log("make deploy ENV=prod ref=v1 backup=0 vars=MEDIA_VERSION | head=E2")
        self.assert_out("Note: CACHE SCRIPTS ignored")
        self.run_step(0, REF="v2")
        self.assert_log("make deploy ENV=prod ref=v2 backup=0 | head=E2")
        self.run_step(64, REF="v2", MEDIA_VERSION="yes\nno")
        self.assert_out("The project variable MEDIA_VERSION must be one line")
        self.run_step(0, ROLLBACK="yes", MEDIA_VERSION="no")
        self.assert_log("make deploy ENV=prod rollback=1 vars=MEDIA_VERSION | head=E2")
        (self.app / "config/deploy/scripts").mkdir(parents=True)
        (self.app / "config/deploy/scripts/reindex.sh").write_text("true\n")
        git(self.app, "add", "config/deploy")
        git(self.app, "-c", "user.email=t@example.invalid", "-c", "user.name=T", "-c", "commit.gpgsign=false", "commit",
            "-q", "-m", "E3")
        git(self.app, "push", "-q", "origin", "HEAD:refs/heads/e3")
        self.pipeline_commit = git(self.app, "rev-parse", "HEAD")
        self.run_step(64, REF="v2")
        self.assert_out("config/deploy/scripts/ is no longer run")

    def test_the_rollback_pipeline_backs_up_undoes_the_later_migrations_and_returns_to_ref(self):
        self.run_step(0, REF="v1")
        self.run_step(0, REF="v2", FAKE_MIGRATIONS="20261201000000-a.sql 20261202000000-b.sql")
        self.run_step(64, action="pipeline-rollback", REF="v2")
        self.assert_out("is the code live now: nothing to roll back")
        self.run_step(64, action="pipeline-rollback", REF="nope")
        self.assert_out("Unknown ref nope in the code repository app/public")
        self.assertEqual(self.make_log(), "")
        self.run_step(0, action="pipeline-rollback", REF="v1", CACHE="no", SCRIPTS="ignored")
        v1 = self.shop["V1"]
        self.assertEqual([line.split(" |")[0] for line in self.make_log().splitlines()],
                         ["make db-backup ENV=prod", f"make db-rollback ENV=prod deployed={v1}",
                          f"make deploy ENV=prod rollback=1 to={v1}"])
        self.assert_out("translation migrations are not undone")
        history = json.loads((self.app / ".generated/release/prod/deployments.json").read_text())
        self.assertEqual((history[-1]["commit"], history[-1]["rollback"]), (v1, True))
        # Empty REF: the deploy before the last, here v2 again; its later deploys applied no migrations.
        self.run_step(0, action="pipeline-rollback")
        self.assertEqual([line.split(" |")[0] for line in self.make_log().splitlines()],
                         ["make db-backup ENV=prod", f"make deploy ENV=prod rollback=1 to={self.shop['V2']}"])

    def test_a_failed_deploy_returns_the_environment_checkout(self):
        self.run_step(2, SHOP_REF="v2", FAIL="deploy", BITBUCKET_COMMIT=self.environments["E2"])
        self.assert_out(f"The deploy failed: the build root is back at the previously live commit {self.environments['E1']}")
        self.assert_root("E1")
        self.run_step(2, SHOP_REF="v2", FAIL="deploy", IMAGES="yes")
        self.assert_out(self.rerun.format(commit=self.environments['E1']) + " with IMAGES=yes")
        self.assert_root("E2")


class GitHub:
    """A GitHub Actions job: environment: production, DEPLOY_ENVIRONMENT, GITHUB_SHA and the JSON contexts.

    The secrets JSON holds GitHub's own github_token as the secrets context does; plain names go to vars.
    """
    rerun = "run the workflow from a branch or tag at commit {commit}"
    plain = {"GRAFANA_BASE_URL"}

    def ci_environment(self):
        secrets = {name: value for name, value in self.secrets.items() if name not in self.plain}
        variables = {name: value for name, value in self.secrets.items() if name in self.plain}
        return {"GITHUB_ACTIONS": "true", "CI": "true", "DEPLOY_ENVIRONMENT": "production",
                "GITHUB_SHA": self.pipeline_commit, "GITHUB_REPOSITORY": "owner/fixture",
                "DEPLOY_SECRETS_JSON": json.dumps({"github_token": "ghs_T0KEN-VALUE", **secrets}),
                "DEPLOY_VARIABLES_JSON": json.dumps({"BUILD_ROOT": "", **variables})}

    def recorded(self, *keys, **variables):
        """The environment the last make step had for these keys."""
        self.run_step(0, LOG_KEYS=" ".join(keys), **variables)
        return json.loads(Path(f"{self.log}.env").read_text().splitlines()[-1])


class GitHubOneRepositoryTest(GitHub, OneRepositoryTest):
    """The same step from GitHub Actions: every inherited test runs again with GitHub's variables."""

    def test_required_variables_missing_nothing_runs_and_the_names_are_given(self):
        del self.secrets["HTPASSWD_API"]
        self.run_step(64, DATABASE_ROOT_PASSWORD="")
        self.assert_out("Environment secrets or variables missing or empty (Settings -> Environments -> production): "
                        "DATABASE_ROOT_PASSWORD HTPASSWD_API")
        self.assert_out("make deploy-variables ENV=prod lists every name and checks GitHub.")
        self.assertNotIn("The job passes no", self.output)
        self.assertEqual(self.make_log(), "")
        self.assert_root("A")
        self.run_step(64, DEPLOY_SECRETS_JSON=None, DEPLOY_VARIABLES_JSON=None)
        self.assert_out("The job passes no DEPLOY_SECRETS_JSON: give it env DEPLOY_SECRETS_JSON: ${{ toJSON(secrets) }}")
        self.assertEqual(self.make_log(), "")

    def test_refuses_outside_a_deployment_step_and_conflicting_settings(self):
        for variables, message in [({"DEPLOY_ENVIRONMENT": "test"}, "Run this from a Staging or Production"),
                                   ({"DEPLOY_ENVIRONMENT": None}, "DEPLOY_ENVIRONMENT is not set"),
                                   ({"GITHUB_ACTIONS": None, "DEPLOY_ENVIRONMENT": None},
                                    "neither BITBUCKET_DEPLOYMENT_ENVIRONMENT nor GITHUB_ACTIONS is set"),
                                   ({"GITHUB_SHA": None}, "Neither REF nor GITHUB_SHA names the commit"),
                                   ({"DEPLOY_SECRETS_JSON": '{"DATABASE_PASSWORD": "VALUE'}, "DEPLOY_SECRETS_JSON is not a JSON object"),
                                   ({"DEPLOY_VARIABLES_JSON": '["VALUE"]'}, "pass ${{ toJSON(vars) }} in the workflow")]:
            self.run_step(64, **variables)
            self.assert_out(message)
            self.assert_out("Nothing was changed.")
        self.assertEqual(self.make_log(), "")
        self.run_step(64, environment="stage")
        self.assert_out("ENV=stage does not match the GitHub deployment environment production")
        self.run_step(0, environment="prod", DEPLOY_ENVIRONMENT="Production-EU")
        self.assert_log(f"make deploy ENV=prod ref={self.commits['C']} backup=0")
        # GitHub's environment names are matched without case, as Bitbucket's.
        self.run_step(0, DEPLOY_ENVIRONMENT="Production")
        self.assert_root("C")

    def test_secrets_and_variables_reach_the_steps_by_name_only(self):
        self.secrets["GRAFANA_BASE_URL"] = "https://grafana.example/VALUE"
        recorded = self.recorded("DATABASE_PASSWORD", "GRAFANA_BASE_URL", "github_token", "BUILD_ROOT",
                                 "DEPLOY_SECRETS_JSON", "DEPLOY_VARIABLES_JSON")
        self.assertEqual(recorded, {"DATABASE_PASSWORD": "db-VALUE-1", "GRAFANA_BASE_URL": "https://grafana.example/VALUE",
                                    "github_token": None, "BUILD_ROOT": "", "DEPLOY_SECRETS_JSON": None,
                                    "DEPLOY_VARIABLES_JSON": None})

    def test_the_jobs_own_environment_wins_and_reserved_names_are_skipped(self):
        self.secrets.update({"REF": "secret-ref", "PATH": "/nowhere", "GITHUB_TOKEN": "x", "RUNNER_TEMP": "/x",
                             "lower_case": "kept-VALUE", "bad-name": "skipped"})
        # The workflow sets REF from its input, empty when not given.
        recorded = self.recorded("PATH", "GITHUB_TOKEN", "RUNNER_TEMP", "lower_case", "bad-name", "DATABASE_PASSWORD",
                                 REF="")
        self.assertNotEqual(recorded["PATH"], "/nowhere")
        self.assertEqual((recorded["GITHUB_TOKEN"], recorded["RUNNER_TEMP"], recorded["bad-name"]), (None, None, None))
        self.assertEqual(recorded["lower_case"], "kept-VALUE")
        # REF set by the job (even empty) wins over a secret of that name.
        self.assert_log(f"make deploy ENV=prod ref={self.commits['C']}")
        self.assertEqual(recorded["DATABASE_PASSWORD"], "db-VALUE-1")
        self.run_step(0, DATABASE_PASSWORD="from-the-job-VALUE", LOG_KEYS="DATABASE_PASSWORD", REF="")
        self.assertEqual(json.loads(Path(f"{self.log}.env").read_text().splitlines()[-1]),
                         {"DATABASE_PASSWORD": "from-the-job-VALUE"})

    def test_a_name_both_secret_and_variable_uses_the_secret(self):
        environment = self.ci_environment()
        variables = json.loads(environment["DEPLOY_VARIABLES_JSON"])
        variables["DATABASE_PASSWORD"] = "plain-VALUE"
        self.run_step(0, DEPLOY_VARIABLES_JSON=json.dumps(variables), LOG_KEYS="DATABASE_PASSWORD")
        self.assert_out("Warning: DATABASE_PASSWORD is both a secret and a configuration variable; the secret is used.")
        self.assertEqual(json.loads(Path(f"{self.log}.env").read_text().splitlines()[-1]),
                         {"DATABASE_PASSWORD": "db-VALUE-1"})


class GitHubSeparateCodeRepositoryTest(GitHub, SeparateCodeRepositoryTest):
    def test_the_environment_follows_the_pipeline_commit_and_the_shop_ref_is_deployed(self):
        self.run_step(64, SHOP_REF="v1", GITHUB_SHA=None)
        self.assert_out("GITHUB_SHA is not set: the environment checkout follows the pipeline commit")
        del self.secrets["PS_SECRET"]
        self.run_step(64, SHOP_REF="v2", PS_API_PUBLIC_KEY="")
        self.assert_out("production): PS_SECRET PS_API_PUBLIC_KEY")
        self.assert_root("E1")
        self.secrets["PS_SECRET"] = "PS_SECRET-VALUE"
        self.run_step(0, SHOP_REF="v1", IMAGES="yes")
        self.assert_log("make deploy ENV=prod ref=v1 backup=0 | head=E2 config=E2 env=E2")
        self.assert_root("E2")
        self.run_step(0, SHOP_REF="v2")
        self.run_step(0, ROLLBACK="yes", REF="")
        self.assert_log("make deploy ENV=prod rollback=1 | head=E2")


class ExtraEnvironmentTest(Fixture):
    """An extra environment (STAGE_ENVIRONMENTS="demo"): its deployment environment carries its own name."""

    deployment = "demo"

    def ci_environment(self):
        return {**super().ci_environment(), "BITBUCKET_DEPLOYMENT_ENVIRONMENT": self.deployment}

    def setUp(self):
        super().setUp()
        example = "MARK={0}\nDEPLOY_CONTEXT=default\nDEPLOY_SSH=\nDEPLOY_PATH=/srv/fixture-demo\n"
        listed = COMMON + 'STAGE_ENVIRONMENTS="demo"\n'
        origin, self.commits = self.repository("environment", [
            ("A", {"env/common.env": listed, "env/demo.env.example": example.format("A"), "config/mark": "A\n"}),
            # B dropped the environment from the list, but left its example.
            ("B", {"env/common.env": COMMON, "env/demo.env.example": example.format("B"), "config/mark": "B\n"})])
        self.app = self.work / "root/app"
        git(self.work, "clone", "-q", "--no-hardlinks", str(origin), str(self.app))
        git(self.app, "checkout", "-q", "--detach", self.commits["A"])
        self.pipeline_commit = self.commits["A"]
        self.secrets = dict(REQUIRED)

    def test_the_deployment_environment_of_its_own_name_deploys_that_environment(self):
        self.run_step(0, REF=self.commits["A"])
        self.assert_log(f"make deploy ENV=demo ref={self.commits['A']} backup=0 | head=A config=A env=A")
        self.assertTrue((self.app / "env/demo.env").is_file())
        self.assertTrue((self.app / ".generated/release/demo/deployments.json").is_file())
        self.run_step(64, REF=self.commits["B"])
        self.assert_out("The deployment environment demo is not an environment of commit")
        self.assert_out("STAGE_ENVIRONMENTS")

    def test_another_name_or_a_mismatch_is_refused(self):
        self.deployment = "test"
        self.run_step(64)
        self.assert_out("Run this from a Staging or Production deployment step, or one named after an extra environment")
        self.deployment = "demo"
        self.run_step(64, environment="stage")
        self.assert_out("ENV=stage does not match")
        self.assertEqual(self.make_log(), "")


class GitHubExtraEnvironmentTest(GitHub, ExtraEnvironmentTest):
    def ci_environment(self):
        return {**GitHub.ci_environment(self), "DEPLOY_ENVIRONMENT": self.deployment}


class DeploymentVariablesListTest(unittest.TestCase):
    def project(self, common, example=""):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="variables-", dir=scratch)
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        (directory / "env").mkdir()
        (directory / "env/common.env").write_text(textwrap.dedent(common))
        (directory / "env/prod.env.example").write_text(textwrap.dedent(example))
        return directory

    def test_setup_names_follow_services_and_profile(self):
        listed = deployment_variables(self.project("PROFILE=prestashop\nPS_VERSION=8.1.5\nSERVICES='dbmonitor'\n"), "prod")
        self.assertEqual([name for name, v in listed.items() if v["required"]],
                         ["DATABASE_PASSWORD", "DATABASE_ROOT_PASSWORD", "PS_COOKIE_KEY", "PS_COOKIE_IV",
                          "PS_NEW_COOKIE_KEY", "PS_SECRET"])
        self.assertEqual([name for name, v in listed.items() if not v["required"]],
                         ["DATABASE_MONITOR_PASSWORD", "DBMONITOR_TOKEN"])
        generic = deployment_variables(self.project("PROFILE=\nPS_VERSION=9.0.0\n", "SERVICES=metrics\n"), "prod")
        self.assertEqual(list(generic), ["DATABASE_PASSWORD", "DATABASE_ROOT_PASSWORD", "DATABASE_MONITOR_PASSWORD",
                                         "METRICS_TOKEN", "METRICS_HTPASSWD"])
        self.assertFalse(generic["METRICS_TOKEN"]["required"])  # the IP allowlist guards /metrics
        tools = deployment_variables(self.project("PROFILE=\nSERVICES='pma mailpit cron backup dbmonitor metrics'\n"), "prod")
        passwords = [name for name in tools if name.endswith("_HTPASSWD")]
        self.assertEqual(passwords, ["PMA_HTPASSWD", "MAILPIT_HTPASSWD", "CRON_HTPASSWD", "BACKUP_HTPASSWD",
                                     "METRICS_HTPASSWD"])
        self.assertTrue(all(tools[name]["secured"] and not tools[name]["required"] for name in passwords),
                        "optional: an empty one leaves the tool to its IP allowlist")

    def test_env_files_decide_what_comes_from_bitbucket(self):
        directory = self.project('APP_ENVIRONMENT="A_KEY B_URL C_FLAG"\nB_URL=https://b.example\nDEPLOY_PLAIN_VARIABLES=A_KEY\n',
                                 "C_FLAG=\nDATABASE_PASSWORD=\nDATABASE_ROOT_PASSWORD=in-the-file\n")
        listed = deployment_variables(directory, "prod")
        # A value in a file wins; a blank setup secret still comes from the process; a blank app name is off.
        self.assertEqual(list(listed), ["DATABASE_PASSWORD", "A_KEY"])
        self.assertFalse(listed["A_KEY"]["secured"])
        (directory / "env/prod.env.example").write_text("API_TOKEN=\n")
        (directory / "env/common.env").write_text("DEPLOY_REQUIRED_VARIABLES=API_TOKEN\n")
        with self.assertRaisesRegex(ValueError, "names API_TOKEN with an empty value, which hides the Deployment variable"):
            deployment_variables(directory, "prod")
        (directory / "env/common.env").write_text("DEPLOY_PLAIN_VARIABLES=TYPO\n")
        with self.assertRaisesRegex(ValueError, "DEPLOY_PLAIN_VARIABLES names TYPO, which no list names"):
            deployment_variables(directory, "prod")
        (directory / "env/common.env").write_text("DEPLOY_OPTIONAL_VARIABLES='lower-case'\n")
        with self.assertRaisesRegex(ValueError, "DEPLOY_OPTIONAL_VARIABLES lists variable names only"):
            deployment_variables(directory, "prod")


class AutoSwitchTest(Fixture):
    """IMAGES=auto and CRON=auto: the step decides from the commits between the live one and the deployed one."""

    def setUp(self):
        super().setUp()
        # One env file for every commit: a change to it alone would need images.
        base = {"env/common.env": COMMON, "env/prod.env.example": "DEPLOY_CONTEXT=default\nDEPLOY_SSH=\nDEPLOY_PATH=/srv/fixture\n",
                "config/mark": "same\n", "config/cron/crontab": "0 * * * * echo hourly\n", "public/index.php": "<?php // A\n"}
        commits = [("A", base),
                   ("B", {"public/index.php": "<?php // B\n"}),  # code only
                   # The crontab and the traffic classes only: both read where they are mounted.
                   ("C", {"config/cron/crontab": "* * * * * echo minute\n", "config/metrics/traffic.php": "<?php return array();\n"}),
                   ("D", {"config/nginx/site.conf": "server {}\n"})]  # the containers' config
        origin, self.commits = self.repository("environment", commits)
        self.app = self.work / "root/app"
        git(self.work, "clone", "-q", "--no-hardlinks", str(origin), str(self.app))
        git(self.app, "checkout", "-q", "--detach", self.commits["A"])
        (self.app / "env/prod.env").write_text((self.app / "env/prod.env.example").read_text())
        self.pipeline_commit = self.commits["B"]
        self.secrets = dict(REQUIRED)
        self.lock = self.app / ".generated/release/prod/images.lock.json"

    def write_lock(self, setup=None):
        setup = setup or git(ROOT, "describe", "--tags", "--always", "--dirty")
        self.lock.parent.mkdir(parents=True, exist_ok=True)
        self.lock.write_text(json.dumps({"setup": setup, "images": {}}))

    def test_images_auto_builds_when_none_were_built_setup_moved_or_the_containers_change(self):
        c = self.commits
        self.run_step(0, IMAGES="auto", REF=c["B"])
        self.assert_out("IMAGES=auto: yes (no release images yet (.generated/release/prod/images.lock.json))")
        self.assert_log("make release ENV=prod | head=B")
        self.write_lock()
        self.run_step(0, IMAGES="auto", REF=c["C"])
        self.assert_out(f"IMAGES=auto: no (nothing image-related changed since {c['B'][:12]})")
        self.assertNotIn("make release", self.make_log(), "a crontab or traffic classes change needs no images")
        self.run_step(0, IMAGES="auto", REF=c["D"])
        self.assert_out(f"IMAGES=auto: yes (changed since {c['C'][:12]}: config/nginx/site.conf)")
        self.assert_log("make deploy-images ENV=prod transfer=0 | head=D")
        self.write_lock("v0.0.1")
        self.run_step(0, IMAGES="auto", REF=c["D"])
        self.assert_out("IMAGES=auto: yes (the images were built with setup v0.0.1, setup is now")
        self.write_lock()
        self.run_step(0, IMAGES="auto", ROLLBACK="yes")
        self.assertNotIn("make release", self.make_log(), "a rollback stays code-only")
        self.assert_log("make deploy ENV=prod rollback=1")

    def test_cron_auto_reloads_after_the_deploy_when_the_crontab_changed(self):
        c = self.commits
        self.run_step(0, REF=c["B"])
        self.assert_out(f"CRON=auto: no (the crontab did not change since {c['A'][:12]})")
        self.assertNotIn("cron-reload", self.make_log())
        self.run_step(0, REF=c["C"])
        self.assert_out(f"CRON=auto: yes (changed since {c['B'][:12]}: config/cron/crontab)")
        self.assertEqual([line.split(" |")[0] for line in self.make_log().splitlines()],
                         [f"make deploy ENV=prod ref={c['C']} backup=0", "make cron-reload ENV=prod"],
                         "after the deploy, on the deployed checkout")
        self.assert_log("make cron-reload ENV=prod | head=C")
        # a rollback over a crontab change reloads too
        self.run_step(0, ROLLBACK="yes")
        self.assert_log("make cron-reload ENV=prod | head=B")
        self.run_step(0, REF=c["C"], CRON="no")
        self.assertNotIn("cron-reload", self.make_log())
        self.run_step(0, REF=c["C"], CRON="yes")
        self.assert_log("make cron-reload ENV=prod | head=C")

    def test_a_refused_crontab_fails_the_step_and_leaves_the_deployed_code(self):
        self.run_step(2, REF=self.commits["C"], FAIL="cron-reload")
        self.assert_log("make cron-reload ENV=prod | head=C")
        self.assertNotIn("back at the previously live commit", self.output)
        self.assertEqual(git(self.app, "log", "-1", "--format=%s"), "C", "the deployed code stays")


class TemplateTest(unittest.TestCase):
    def test_the_example_pipeline_runs_the_step_with_the_variables_it_reads(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        text = (ROOT / "templates/pipelines/bitbucket-pipelines.yml").read_text()
        self.assertEqual([line for line in text.splitlines() if line.lstrip().startswith("#")], [],
                         "a project's copy carries no comments")
        model = yaml.safe_load(text)
        self.assertEqual(list(model["pipelines"]["custom"]),
                         ["deploy-stage", "deploy-production", "rollback-stage", "rollback-production"])
        for name, deployment, target, names in (
                ("deploy-stage", "Staging", "pipeline-deploy", ["REF", "IMAGES", "CRON", "BACKUP"]),
                ("deploy-production", "Production", "pipeline-deploy", None),
                ("rollback-stage", "Staging", "pipeline-rollback", ["REF", "IMAGES"]),
                ("rollback-production", "Production", "pipeline-rollback", None)):
            variables, step = model["pipelines"]["custom"][name]
            if names:
                self.assertEqual([v["name"] for v in variables["variables"]], names)
            self.assertEqual(step["step"]["deployment"], deployment)
            self.assertIn(f'make -C "$BUILD_ROOT/app" {target}', step["step"]["script"])
            self.assertIn("self.hosted", step["step"]["runs-on"])
        from project_pipeline import SWITCHES
        switches = dict(SWITCHES)
        for variable in model["pipelines"]["custom"]["deploy-stage"][0]["variables"]:
            if "default" in variable:
                self.assertEqual(variable["default"], switches[variable["name"]] if variable["name"] != "IMAGES" else "auto")

    def test_the_github_workflow_runs_the_step_with_the_variables_it_reads(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        from project_env_files import DEPLOYMENT_ENVIRONMENTS
        from project_pipeline import SECRETS_JSON, VARIABLES_JSON
        text = (ROOT / "templates/pipelines/github-deploy.yml").read_text()
        self.assertEqual([line for line in text.splitlines() if line.lstrip().startswith("#")], [])
        model = yaml.safe_load(text)
        inputs = model[True]["workflow_dispatch"]["inputs"]  # YAML 1.1 reads the key on as true
        self.assertEqual(list(inputs), ["environment", "operation", "ref", "images", "cron", "backup"])
        self.assertEqual(inputs["environment"]["options"], list(DEPLOYMENT_ENVIRONMENTS))
        for name, options, default in (("images", ["auto", "no", "yes"], "auto"), ("cron", ["auto", "no", "yes"], "auto"),
                                       ("operation", ["deploy", "rollback"], "deploy"),
                                       ("backup", ["no", "yes"], "no")):
            self.assertEqual((inputs[name]["type"], sorted(inputs[name]["options"]), inputs[name]["default"]),
                             ("choice", options, default))
        job = model["jobs"]["deploy"]
        self.assertEqual(job["runs-on"], ["self-hosted", "linux", "setup.build"])
        self.assertEqual(job["environment"], "${{ inputs.environment }}")
        self.assertEqual(job["concurrency"], {"group": "deploy-${{ inputs.environment }}", "cancel-in-progress": False})
        self.assertEqual(model["permissions"], {"contents": "read"})
        [step] = job["steps"]
        self.assertEqual(step["env"], {
            "DEPLOY_ENVIRONMENT": "${{ inputs.environment }}", "OPERATION": "${{ inputs.operation }}",
            "REF": "${{ inputs.ref }}", "IMAGES": "${{ inputs.images }}", "CRON": "${{ inputs.cron }}",
            "BACKUP": "${{ inputs.backup }}",
            "BUILD_ROOT": "${{ vars.BUILD_ROOT }}", SECRETS_JSON: "${{ toJSON(secrets) }}",
            VARIABLES_JSON: "${{ toJSON(vars) }}"})
        self.assertIn('make -C "$BUILD_ROOT/app" "pipeline-$OPERATION"', step["run"])
        self.assertEqual(step["shell"], "bash")
        self.assertNotIn("checkout", json.dumps(job), "the build root, not a runner clone, is deployed")
        # The build root: vars.BUILD_ROOT, else setup-server's projects/<repository name in lower case>.
        script = step["run"].replace('make -C "$BUILD_ROOT/app" "pipeline-$OPERATION"', 'echo "$BUILD_ROOT pipeline-$OPERATION"')
        for variables, expected in (({}, "/srv/setup-server/projects/dockerdevelopmentenvironment"),
                                    ({"SETUP_SERVER_ROOT": "/opt/ss"}, "/opt/ss/projects/dockerdevelopmentenvironment"),
                                    ({"BUILD_ROOT": "/srv/elsewhere"}, "/srv/elsewhere")):
            environment = {"PATH": os.environ["PATH"], "GITHUB_REPOSITORY": "BigSant/DockerDevelopmentEnvironment",
                           "BUILD_ROOT": "", "OPERATION": "rollback", **variables}
            result = subprocess.run(["bash", "-e", "-c", script], env=environment, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), f"{expected} pipeline-rollback", result.stderr)
        result = subprocess.run(["bash", "-e", "-c", script], env={"PATH": os.environ["PATH"], "OPERATION": "drop",
                                "GITHUB_REPOSITORY": "a/b"}, capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr.strip()), (64, "operation must be deploy or rollback"))


if __name__ == "__main__":
    unittest.main()
