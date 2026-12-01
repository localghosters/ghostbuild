# Supported ecosystems

## Implemented

### Python (adapter id: `python`)

Detected from `pyproject.toml` (or a legacy `setup.py`). The build backend is read from
`[build-system]` and reported as:

| Backend | Reported as |
| --- | --- |
| `setuptools.build_meta` | setuptools |
| `hatchling.build` | hatch |
| `poetry.core.masonry.api` | poetry |
| `pdm.backend`, `pdm.pep517.api` | pdm |
| `flit_core.buildapi` | flit |

Builds are run with `python -m build --sdist --wheel`, so any PEP 517 backend works in
principle, but only the backends above are specifically recognised. Output artifacts
are wheels (`*.whl`) and source distributions (`*.tar.gz`).

Limits: no lock-file based environment recreation. The adapter warns when build
requirements are not pinned. The Docker rebuild installs the build frontend and build
requirements from the network inside the container.

### Node.js (adapter id: `node`)

Detected from a `package.json`. If a directory has both `pyproject.toml` and `package.json`
it is treated as a Python project. The build is `npm pack --pack-destination <dir>`, run in a
temporary copy of the project (or inside a `node:<major>-slim` container for the independent
rebuild); the artifact is the resulting `.tgz`.

What is reported: name, version, dev dependencies as build requirements, dependencies, lock
files (`package-lock.json`, `npm-shrinkwrap.json`, `yarn.lock`, `pnpm-lock.yaml`, `bun.lock`,
`bun.lockb`), `engines.node`, and a note when `packageManager` names something other than npm.

Things to know:

- **Lifecycle scripts run.** `npm pack` runs `prepack` and `prepare` (and `postpack`). That is
  project code. There is deliberately no "ignore scripts" option: with npm 10.9.9, `--ignore-scripts`
  did not stop `prepare` from running when packing the current directory, so it would not be a
  safety guarantee.
- **No dependency installation.** GhostBuild does not run `npm install` or `npm ci`. If a script needs
  dependencies, install them in the project first; `node_modules/` is copied into both builds
  (a warning says so). If the scripts fail, the result is inconclusive.
- **`dist/` and `build/` are copied as they are.** For Python those directories are treated as old
  build output and left out; for npm they are often committed and listed in `files`, so dropping
  them would silently change the package. A warning is shown when they exist: if an earlier
  build generated them, both packages contain the same stale files and the result says nothing
  about how they are produced.
- npm normalises the archive timestamps itself, so a plain package often matches exactly; the
  interesting differences usually come from scripts that embed times, paths or versions.
- Only npm is used, even if the project uses yarn, pnpm or bun.
- Only tested on Linux, with npm 10 and Node 22. The Docker rebuild path is covered by tests that
  fake Docker; it has not yet been exercised against a real container.

## Planned, not implemented

Nothing below is implemented. They are listed so contributors know the intended direction.

- Rust / Cargo
- Go
- Java

## Adding an adapter

Subclass `BuildAdapter` ([architecture](architecture.md)), register it, add fixture-based
tests that do not run real builds, and document it here.
