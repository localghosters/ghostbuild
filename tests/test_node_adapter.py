"""Node.js adapter. External commands are faked; no project build or npm install ever runs."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import FakeRunner, make_targz
from ghostbuild.adapters import node as node_module
from ghostbuild.adapters.node import NodeAdapter
from ghostbuild.config import Config, parse_config
from ghostbuild.detection import detect_project
from ghostbuild.engine.artifacts import classify_artifact
from ghostbuild.engine.executor import CommandResult
from ghostbuild.engine.verifier import compare_directories, verify_project
from ghostbuild.engine.workspace import copy_source
from ghostbuild.errors import ConfigError, UnsupportedProjectError
from ghostbuild.models import ArtifactStatus, Verdict
from ghostbuild.reports.html_report import render_html
from ghostbuild.utils.environment import capture_host_environment

PACKAGE_JSON = json.dumps({
    "name": "demo",
    "version": "1.2.3",
    "dependencies": {"left-pad": "^1.3.0"},
    "devDependencies": {"typescript": "~5.4.0"},
})  # fmt: skip


@pytest.fixture
def fake_node(monkeypatch):
    """Pretend node 22.1.0 and npm 10.9.9 are installed, without running them."""
    monkeypatch.setattr(node_module.shutil, "which", lambda name: f"/fake/bin/{name}")
    versions = {"npm": "10.9.9", "node": "v22.1.0"}
    monkeypatch.setattr(node_module, "_tool_version", lambda exe: versions.get(Path(exe).name) if exe else None)


def node_project(make_project, package_json: str = PACKAGE_JSON, name: str = "proj", **files: str) -> Path:
    return make_project(None, name=name, **{"package.json": package_json, **files})


# ------------------------------------------------------------------ detection and inspection


def test_package_json_selects_the_node_adapter(make_project):
    adapter, info = detect_project(node_project(make_project))
    assert adapter.id == "node" and info.language == "Node.js" and info.build_system == "npm"
    assert (info.name, info.version) == ("demo", "1.2.3")
    assert info.dependencies == ["left-pad@^1.3.0"] and info.build_requires == ["typescript@~5.4.0"]
    assert info.config_files == ["package.json"] and info.requires_python is None


def test_python_wins_when_both_ecosystems_are_present(make_project):
    root = node_project(make_project)
    (root / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "1"\n', encoding="utf-8")
    assert detect_project(root)[0].id == "python"


def test_directory_without_either_manifest_lists_node_in_the_error(tmp_path):
    with pytest.raises(UnsupportedProjectError, match="package.json"):
        detect_project(tmp_path)


def test_lock_files_and_config_files_are_listed(make_project):
    root = node_project(make_project, **{"package-lock.json": "{}", ".npmrc": "", "yarn.lock": ""})
    info = detect_project(root)[1]
    assert info.lock_files == ["package-lock.json", "yarn.lock"]
    assert {".npmrc", "package-lock.json", "yarn.lock"} <= set(info.config_files)


def test_missing_name_or_version_is_noted_not_guessed(make_project):
    info = detect_project(node_project(make_project, '{"private": true}'))[1]
    assert info.name is None and info.version is None
    assert any("name and a version" in n for n in info.notes)


def test_non_npm_package_manager_is_noted(make_project):
    info = detect_project(node_project(make_project, '{"name":"a","version":"1","packageManager":"pnpm@9.0.0"}'))[1]
    assert any("pnpm@9.0.0" in n and "always packs with npm" in n for n in info.notes)
    info = detect_project(node_project(make_project, name="other", **{"pnpm-lock.yaml": ""}))[1]
    assert any("non-npm lock file" in n for n in info.notes)


def test_engines_node_is_reported_as_a_fact(make_project):
    info = detect_project(node_project(make_project, '{"name":"a","version":"1","engines":{"node":">=18"}}'))[1]
    assert any("engines.node: >=18" in n for n in info.notes)


def test_malformed_dependency_tables_are_ignored(make_project):
    info = detect_project(node_project(make_project, '{"name":"a","version":"1","dependencies":["x"],"devDependencies":{"y":1}}'))[1]
    assert info.dependencies == [] and info.build_requires == []


@pytest.mark.parametrize("text, message", [("{not json", "not valid JSON"), ("[1, 2]", "JSON object")])
def test_invalid_package_json_is_a_clear_error(make_project, text, message):
    with pytest.raises(ConfigError, match=message):
        detect_project(node_project(make_project, text))


# ------------------------------------------------------------------ commands and isolation


def test_build_command_is_an_argument_list_without_a_shell(fake_node):
    out = Path("/out dir")
    command = NodeAdapter().build_command(Path("<source>"), out, Config())
    assert command == ["/fake/bin/npm", "pack", "--pack-destination", str(out), "--no-update-notifier"]


def test_there_is_no_custom_build_command(fake_node):
    assert NodeAdapter().has_custom_build_command(Config()) is False


def test_container_image_follows_the_local_node_major_version(fake_node):
    assert NodeAdapter().container_image(Config()) == "node:22-slim"


def test_container_image_override_and_fallback(monkeypatch):
    monkeypatch.setattr(node_module, "_tool_version", lambda exe: None)
    assert NodeAdapter().container_image(Config()) == "node:lts-slim"
    config = Config()
    config.node.docker_image = "node:20-bookworm-slim"
    assert NodeAdapter().container_image(config) == "node:20-bookworm-slim"


def test_container_script_packs_into_the_output_mount():
    script = NodeAdapter().container_script(Config())
    assert "npm pack --pack-destination /out" in script and "cd /tmp/work" in script
    js = script.split("node -e '", 1)[1].split("'\nnpm pack", 1)[0]
    assert "'" not in js  # would end the shell quoting early


@pytest.mark.skipif(shutil.which("node") is None or shutil.which("npm") is None, reason="needs node and npm")
def test_container_environment_report_script_really_runs():
    """Runs only GhostBuild's own report snippet (it calls ``npm --version``), never project code."""
    script = NodeAdapter().container_script(Config())
    js = script.split("node -e '", 1)[1].split("'\nnpm pack", 1)[0]
    done = subprocess.run([shutil.which("node"), "-e", js], capture_output=True, text=True, timeout=60, check=True,
                          stdin=subprocess.DEVNULL)
    line = next(l for l in done.stdout.splitlines() if l.startswith("GHOSTBUILD_ENV "))
    report = json.loads(line.split(" ", 1)[1])
    assert report["build_tool"].startswith("npm ") and " / node v" in report["build_tool"]
    assert report["os"] and report["architecture"]


def test_missing_node_or_npm_is_reported(monkeypatch):
    monkeypatch.setattr(node_module.shutil, "which", lambda name: None)
    problems = NodeAdapter().missing_prerequisites(Config())
    assert len(problems) == 1 and "node and npm not found" in problems[0]
    monkeypatch.setattr(node_module.shutil, "which", lambda name: "/bin/x")
    assert NodeAdapter().missing_prerequisites(Config()) == []


def test_tool_versions_are_probed_outside_the_project(monkeypatch):
    calls = []

    def fake_run(command, *, cwd, env, timeout):
        calls.append((list(command), cwd))
        return CommandResult(list(command), 0, "10.9.9\nsecond line\n", "", "t", 0.0)

    monkeypatch.setattr(node_module, "run_command", fake_run)
    assert node_module._tool_version("/bin/npm") == "10.9.9"
    assert calls == [(["/bin/npm", "--version"], Path(node_module.tempfile.gettempdir()))]
    assert node_module._tool_version(None) is None


def test_failed_probe_means_unknown_version(monkeypatch):
    monkeypatch.setattr(node_module, "run_command", lambda *a, **k: CommandResult(["x"], 1, "", "boom", "t", 0.0))
    assert node_module._tool_version("/bin/npm") is None


def test_available_tools_and_build_tool_description(fake_node):
    adapter = NodeAdapter()
    tools = adapter.available_tools()
    assert tools["node"] == "v22.1.0 (/fake/bin/node)" and tools["npm"] == "10.9.9 (/fake/bin/npm)"
    assert adapter.describe_build_tool() == "npm 10.9.9 / node v22.1.0"


# ------------------------------------------------------------------ warnings and source copy


def test_lifecycle_scripts_are_warned_about_and_lock_file_absence_too(make_project):
    root = node_project(make_project, '{"name":"a","version":"1","scripts":{"prepack":"tsc","test":"x"}}')
    adapter, info = detect_project(root)
    warnings = adapter.collect_warnings(info)
    assert any("defines prepack" in w and "inconclusive" in w for w in warnings)
    assert any("No lock file" in w for w in warnings)
    (root / "package-lock.json").write_text("{}", encoding="utf-8")
    adapter, info = detect_project(root)
    assert not any("No lock file" in w for w in adapter.collect_warnings(info))


def test_plain_package_has_no_warnings(make_project):
    adapter, info = detect_project(node_project(make_project))
    assert adapter.collect_warnings(info) == []


def test_committed_output_and_installed_modules_are_disclosed(make_project):
    root = node_project(make_project)
    for directory in ("dist", "build", "node_modules"):
        (root / directory).mkdir()
    adapter, info = detect_project(root)
    text = " ".join(adapter.collect_warnings(info))
    assert "dist/ exists" in text and "build/ exists" in text and "node_modules/ is copied" in text


def test_collect_warnings_tolerates_a_package_json_that_disappears(make_project):
    root = node_project(make_project)
    adapter, info = detect_project(root)
    (root / "package.json").write_text("{broken", encoding="utf-8")
    assert adapter.collect_warnings(info) == []


def test_source_copy_keeps_dist_and_build_for_node_but_not_results(tmp_path):
    project = tmp_path / "proj"
    for directory in ("dist", "build", "ghostbuild-results"):
        (project / directory).mkdir(parents=True)
        (project / directory / "f.txt").write_text("x")
    adapter = NodeAdapter()
    copy_source(project, tmp_path / "node-copy", root_excludes=adapter.copy_root_excludes)
    assert sorted(p.name for p in (tmp_path / "node-copy").iterdir()) == ["build", "dist"]
    copy_source(project, tmp_path / "default-copy")  # Python default is unchanged
    assert list((tmp_path / "default-copy").iterdir()) == []


# ------------------------------------------------------------------ artifacts and reports


def test_tgz_is_an_npm_package_and_tar_gz_is_still_an_sdist():
    assert classify_artifact("demo-1.2.3.tgz") == "npm-package"
    assert classify_artifact("demo-1.2.3.tar.gz") == "sdist"


def test_default_artifact_patterns_find_tarballs():
    assert "*.tgz" in Config().artifacts.patterns


def test_node_config_section(tmp_path):
    config = parse_config({"node": {"docker_image": "node:20-slim"}})
    assert config.node.docker_image == "node:20-slim"
    assert parse_config({"node": {"docker_image": ""}}).node.docker_image is None
    with pytest.raises(ConfigError, match="Unknown setting"):
        parse_config({"node": {"ignore_scripts": True}})


def test_python_facts_are_left_out_for_non_python_builds():
    assert capture_host_environment("npm 10", {}, python=False).python_version is None
    assert capture_host_environment("build 1", {}).python_version is not None


def test_comparing_npm_tarballs_inspects_their_members(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    make_targz(a / "demo-1.0.0.tgz", {"package/index.js": "1\n", "package/package.json": "{}"})
    make_targz(b / "demo-1.0.0.tgz", {"package/index.js": "2\n", "package/package.json": "{}"})
    result = compare_directories(a, b, Config())
    art = result.comparison.artifacts[0]
    assert art.kind == "npm-package" and art.status is ArtifactStatus.DIFFERENT
    assert [d.path for d in art.file_differences] == ["package/index.js"]
    assert result.verdict is Verdict.NON_REPRODUCIBLE


# ------------------------------------------------------------------ the verification workflow


@pytest.fixture
def run_node(tmp_path, make_project, monkeypatch, fake_node):
    root = node_project(make_project, **{"index.js": "module.exports = 1;\n"})
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    config = Config()
    config.workspace.temp_dir = str(scratch)
    adapter, info = detect_project(root)

    def run(runner, mode="local"):
        monkeypatch.setattr("ghostbuild.engine.verifier.run_command", runner)
        return verify_project(root, adapter, info, config, mode=mode, timeout=5)

    return root, scratch, run


def identical_tarballs(number: int, output_dir: Path) -> None:
    make_targz(output_dir / "demo-1.2.3.tgz", {"package/index.js": "1\n"})


def differing_tarballs(number: int, output_dir: Path) -> None:
    make_targz(output_dir / "demo-1.2.3.tgz", {"package/index.js": f"built {number}\n"})


def test_identical_local_builds_are_reproducible_but_flagged_as_same_host(run_node):
    root, scratch, run = run_node
    runner = FakeRunner(identical_tarballs)
    result = run(runner)
    assert result.verdict is Verdict.REPRODUCIBLE and runner.build_count == 2
    assert result.comparison.artifacts[0].kind == "npm-package"
    assert any("does not demonstrate reproducibility across independent" in r for r in result.verdict_reasons)
    original = result.original_build
    assert original.command[1:3] == ["pack", "--pack-destination"]
    assert original.environment.python_version is None  # a Node build records no Python facts
    assert original.environment.build_tool == "npm 10.9.9 / node v22.1.0"
    assert list(scratch.iterdir()) == []  # temporary workspaces cleaned up
    assert sorted(p.name for p in root.iterdir()) == ["index.js", "package.json"]  # original untouched


def test_a_build_that_embeds_changing_content_is_non_reproducible_and_names_the_file(run_node):
    result = run_node[2](FakeRunner(differing_tarballs))
    assert result.verdict is Verdict.NON_REPRODUCIBLE
    art = result.comparison.artifacts[0]
    assert [d.path for d in art.file_differences] == ["package/index.js"]
    assert any("Contents of non-metadata files differ" in h for h in art.hypotheses)


def test_failed_npm_build_is_inconclusive_never_reproducible(run_node):
    result = run_node[2](FakeRunner(identical_tarballs, build_returncodes=(1, 0)))
    assert result.verdict is Verdict.INCONCLUSIVE and result.rebuilt_build is None


def test_docker_rebuild_uses_a_node_image_and_the_npm_script(run_node):
    result = None
    runner = FakeRunner(identical_tarballs)
    result = run_node[2](runner, mode="docker")
    docker_run = next(c["command"] for c in runner.calls if c["command"][:2] == ["docker", "run"])
    assert "node:22-slim" in docker_run and docker_run[-3] == "sh"
    assert "npm pack --pack-destination /out" in docker_run[-1]
    assert result.isolation.mode == "docker" and result.isolation.image == "node:22-slim"
    assert result.verdict is Verdict.REPRODUCIBLE


def test_html_report_hides_requires_python_for_node_projects(run_node):
    result = run_node[2](FakeRunner(identical_tarballs))
    data = result.to_dict()
    assert data["project"]["requires_python"] is None
    page = render_html(data)
    assert "Requires Python" not in page and "Node.js" in page and "npm-package" in page