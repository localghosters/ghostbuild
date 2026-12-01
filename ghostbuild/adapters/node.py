"""Node.js build adapter: packages a project with ``npm pack`` and compares the tarballs.

Scope (see docs/supported-ecosystems.md): the artifact is the ``.tgz`` that ``npm pack``
produces. GhostBuild does not install dependencies; if a ``prepare``/``prepack`` script needs
them, install them in the project first (``node_modules`` is copied into both builds) or the
build fails and the result is inconclusive.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ghostbuild.adapters.base import BuildAdapter
from ghostbuild.config import Config
from ghostbuild.engine.executor import run_command
from ghostbuild.errors import ConfigError
from ghostbuild.models import ProjectInfo
from ghostbuild.utils.environment import build_env

_CONFIG_FILES = (
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "bun.lock", "bun.lockb", ".npmrc", ".npmignore", ".nvmrc", ".node-version", "tsconfig.json",
    "ghostbuild.toml",
)  # fmt: skip
_LOCK_FILES = ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb")
_LIFECYCLE_SCRIPTS = ("prepare", "prepack", "postpack")
_PROBE_TIMEOUT_SECONDS = 20

# Single quotes are not allowed inside: the script is passed to ``node -e '...'``.
_ENV_REPORT_JS = (
    'const cp = require("child_process"), os = require("os");'
    'const npm = cp.execFileSync("npm", ["--version"]).toString().trim();'
    "console.log(\"GHOSTBUILD_ENV \" + JSON.stringify({"
    'os: os.platform() + "-" + os.release(), architecture: os.machine(),'
    'build_tool: "npm " + npm + " / node " + process.version,'
    "locale: process.env.LC_ALL || process.env.LANG || null,"
    "timezone: process.env.TZ || Intl.DateTimeFormat().resolvedOptions().timeZone}))"
)
_CONTAINER_SCRIPT = f"""\
set -eu
export HOME=/tmp/ghostbuild-home
mkdir -p "$HOME" /tmp/work
cp -a /src/. /tmp/work/
cd /tmp/work
node -e '{_ENV_REPORT_JS}'
npm pack --pack-destination /out --no-update-notifier
"""


def _tool_version(executable: str | None) -> str | None:
    """Return ``<tool> --version`` output, run outside the project so nothing in it is read."""
    if executable is None:
        return None
    result = run_command(
        [executable, "--version"],
        cwd=Path(tempfile.gettempdir()),
        env=build_env(),
        timeout=_PROBE_TIMEOUT_SECONDS,
    )
    first_line = result.stdout.strip().splitlines()[0] if result.succeeded and result.stdout.strip() else ""
    return first_line or None


def _load_package_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object.")
    return data


def _as_specs(table: Any) -> list[str]:
    """Turn a ``dependencies``-style table into ``name@range`` strings, ignoring malformed entries."""
    if not isinstance(table, dict):
        return []
    return [f"{name}@{spec}" for name, spec in table.items() if isinstance(spec, str)]


class NodeAdapter(BuildAdapter):
    """Builds Node.js projects with ``npm pack``."""

    id = "node"
    language = "Node.js"
    # ``dist/`` and ``build/`` are often committed and listed in ``files``; dropping them from the
    # copy would silently change the package contents. Only GhostBuild's own results are left out.
    copy_root_excludes = ("ghostbuild-results",)

    def detect(self, project_dir: Path) -> bool:
        return (project_dir / "package.json").is_file()

    def inspect(self, project_dir: Path) -> ProjectInfo:
        data = _load_package_json(project_dir / "package.json")
        notes: list[str] = []
        name = data.get("name") if isinstance(data.get("name"), str) else None
        version = data.get("version") if isinstance(data.get("version"), str) else None
        if name is None or version is None:
            notes.append("package.json needs both a name and a version; npm pack fails without them.")

        manager = data.get("packageManager")
        if isinstance(manager, str) and not manager.startswith("npm@"):
            notes.append(
                f"package.json declares packageManager {manager}; GhostBuild always packs with npm."
            )
        elif not (project_dir / "package-lock.json").is_file() and any(
            (project_dir / f).is_file() for f in ("yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb")
        ):
            notes.append("A non-npm lock file was found; GhostBuild always packs with npm.")
        engines = data.get("engines")
        if isinstance(engines, dict) and isinstance(engines.get("node"), str):
            notes.append(f"Declares engines.node: {engines['node']}.")

        return ProjectInfo(
            path=str(project_dir),
            name=name,
            version=version,
            language=self.language,
            build_system="npm",
            build_backend=None,
            adapter=self.id,
            config_files=[f for f in _CONFIG_FILES if (project_dir / f).is_file()],
            build_requires=_as_specs(data.get("devDependencies")),
            dependencies=_as_specs(data.get("dependencies")),
            requires_python=None,
            lock_files=[f for f in _LOCK_FILES if (project_dir / f).is_file()],
            notes=notes,
        )

    def available_tools(self) -> dict[str, str | None]:
        tools: dict[str, str | None] = {}
        for executable in ("node", "npm"):
            path = shutil.which(executable)
            version = _tool_version(path)
            tools[executable] = f"{version} ({path})" if version else path
        for executable in ("yarn", "pnpm"):
            tools[executable] = shutil.which(executable)
        return tools

    def describe_build_tool(self) -> str | None:
        npm, node = _tool_version(shutil.which("npm")), _tool_version(shutil.which("node"))
        return f"npm {npm} / node {node}" if npm and node else None

    def missing_prerequisites(self, config: Config) -> list[str]:
        missing = [tool for tool in ("node", "npm") if shutil.which(tool) is None]
        if missing:
            return [
                f"{' and '.join(missing)} not found on PATH. Install Node.js (it includes npm) "
                "to build this project locally."
            ]
        return []

    def has_custom_build_command(self, config: Config) -> bool:
        return False

    def build_command(self, source_dir: Path, output_dir: Path, config: Config) -> list[str]:
        # Runs with the copied source as the working directory.
        npm = shutil.which("npm") or "npm"
        return [npm, "pack", "--pack-destination", str(output_dir), "--no-update-notifier"]

    def container_image(self, config: Config) -> str:
        if config.node.docker_image:
            return config.node.docker_image
        match = re.match(r"v?(\d+)\.", _tool_version(shutil.which("node")) or "")
        return f"node:{match.group(1)}-slim" if match else "node:lts-slim"

    def container_script(self, config: Config) -> str:
        return _CONTAINER_SCRIPT

    def collect_warnings(self, project: ProjectInfo) -> list[str]:
        root = Path(project.path)
        warnings: list[str] = []
        try:
            data = _load_package_json(root / "package.json")
        except ConfigError:
            return warnings
        scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
        lifecycle = [name for name in _LIFECYCLE_SCRIPTS if name in scripts]
        if lifecycle:
            warnings.append(
                f"package.json defines {', '.join(lifecycle)}. npm pack runs these scripts "
                "(project code), and they may need installed dependencies; if they fail the result "
                "is inconclusive."
            )
            if not project.lock_files:
                warnings.append(
                    "No lock file was found, so dependency versions used by those scripts are not pinned."
                )
        for directory in ("dist", "build"):
            if (root / directory).is_dir():
                warnings.append(
                    f"{directory}/ exists and is copied unchanged into both builds. If an earlier "
                    "build generated it, both packages contain the same stale files and the result "
                    "says nothing about how it is produced."
                )
        if (root / "node_modules").is_dir():
            warnings.append(
                "node_modules/ is copied into both builds as installed state. For Docker rebuilds, "
                "native modules built for this machine may not work in the container."
            )
        return warnings
