# setup – a shared Docker environment for PHP projects

One shared checkout (`~/Projects/setup`) prepares and runs a separate Docker environment for every PHP project (PrestaShop 1.6–9, Akeneo or generic PHP): nginx-proxy, Apache, PHP-FPM and MySQL/MariaDB, plus phpMyAdmin, Mailpit, cron, Redis, Memcached and other services on demand. The same CORE runs locally and in test, STAGE and LIVE environments; only the env values differ.

## Quick start

A machine is prepared once (the sudo password is asked once):

```bash
git clone git@github.com:BigSant/DockerDevelopmentEnvironment.git ~/Projects/setup
~/Projects/setup/install-host
```

An existing project starts from a clean clone with one command, without sudo:

```bash
cd ~/Projects/demo/app
make setup
make db-load set=dev
```

`make setup` prepares the env, the local domain, TLS and the images, and starts the services. It does not touch the database: you load data on purpose (`make db-load` or `make db-import file=…`).

A new project's files are created from questions or from parameters:

```bash
cd ~/Projects/setup
./create-project
./create-project demo --profile prestashop --ps-version 9.0.2 --php-version 8.4 \
  --database mysql --database-version 8.4 --services "pma mailpit" --ci bitbucket
```

## Documentation

- **[Guide (Lithuanian)](doc/lt/README.md)** – from the first start to services, database as code, tests, releases and deploys.
- **[ARCHITECTURE.md](doc/ARCHITECTURE.md)** – a short architecture description for agents and maintainers.
- **[RELEASES.md](doc/RELEASES.md)** – what changed in each version.
- **[LIVE probe](tools/live-probe/README.md)** – one PHP file that reads setup's env values on a LIVE server and prepares a report for an LLM.

In a project, `make help` lists every command.

## Maintenance rule

A change to the Docker logic (Dockerfiles, Compose, the runner, profiles, drop-in points) updates `doc/lt/` and `doc/ARCHITECTURE.md` in the same change. A new setting goes into `docker/project-settings.yaml`.

Every merge to `master` releases itself once CI passed (`.github/workflows/release.yml`): the `## Unreleased` section
of `doc/RELEASES.md` becomes the new version, `VERSION` moves, and the commit "Release X.Y.Z" is tagged `vX.Y.Z`. So
the newest release tag is always `master`. A change adds its line under `## Unreleased`; the heading says the step:
no mark – patch, `(minor)` – a new feature with nothing to change in projects, `(major)` – projects must change. Never
change `VERSION` or tags by hand.

The same successful release pushes the `deploy/local` branch in one atomic push. setup-server's
`bin/install-auto-update` timer can update a local `master` clone from it automatically:
fast-forward only, only without local changes, with local tests and a rollback after a failure.
See [preparing the local update](doc/lt/02-pradzia.md#automatinis-bendro-setup-atnaujinimas) (Lithuanian).

After publishing a release, the `Release` workflow also runs the `local-update` job on this repository's
runner `[self-hosted, linux, setup.build]`. It starts the local update service and checks the clean clones and that
they match the channels CI approved. setup-server's `bin/install-runner --provider github` prepares the runner; its
account needs a non-interactive permission to start `setup-server-auto-update.service`. Every `Setup compatibility`
and `Release` job runs on this local runner. CI checks every push to a branch of this repository, so a PR from the
same repository is checked from its branch's commit. These workflows do not run for pull requests from forks; a
reviewed change is first moved to a trusted branch of this repository. Without the local runner the job waits in the
queue; the existing local timer keeps checking the channel on its own.

Only the owner and the collaborators the owner adds push to this repository or open pull requests in it.

Tests: `tests/run` (`tests/run --help` for the B levels).

## License

[MIT](LICENSE): free to use, copy, modify and distribute, including for commercial use, as long as the copyright and
licence notice stay with the copies.
