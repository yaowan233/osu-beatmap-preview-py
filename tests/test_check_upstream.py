from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CORE = "osu-beatmap-preview-core"
CLI = "osu-beatmap-preview-cli"
SKIN = "osu-beatmap-preview-skin"


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            *args,
        ],
        text=True,
    ).strip()


@pytest.mark.skipif(sys.version_info < (3, 11), reason="check_upstream uses tomllib")
def test_prepare_upstream_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tomllib

    upstream, project = tmp_path / "upstream", tmp_path / "project"
    for root in (upstream, project):
        root.mkdir()
        git(root, "init", "-q")
        git(root, "config", "core.autocrlf", "input")

    crates = upstream / "crates"
    for name in (CORE, CLI):
        (crates / name).mkdir(parents=True)
        (crates / name / "Cargo.toml").write_text('[package]\nversion = "1.6.1"\n')
    (upstream / "LICENSE").write_text("MIT\n")
    config = upstream / "assets/shared_config.yml"
    config.parent.mkdir()
    config.write_text("cursor: false\n")
    old = crates / CORE / "src/catch.rs"
    old.parent.mkdir()
    fixture = "../osu-beatmap-preview-web/test/fixtures/"
    source = (
        "#![cfg(test)]\n\n// Keep this replay test when moving it into a submodule.\n"
        f'const MAP: &[u8] = include_bytes!("../../{fixture}a.osu");\n'
        "\n#[test]\nfn replay_fixture_is_present() {\n    assert!(!MAP.is_empty());\n}\n"
    )
    old.write_text(source)
    git(upstream, "add", ".")
    git(upstream, "commit", "-qm", "base")
    base = git(upstream, "rev-parse", "HEAD")

    vendor = project / "vendor"
    shutil.copytree(crates, vendor)
    shutil.copytree(config.parent, vendor / CORE / "assets")
    local = vendor / CORE / "src/catch.rs"
    local.write_text("// local\n" + source.replace(fixture, "assets/test-fixtures/"))
    for name in (CORE, CLI):
        (vendor / name / "UPSTREAM.toml").write_text(
            f'repository = "{upstream.as_uri()}"\nversion = "1.6.1"\nrevision = "{base}"\n'
        )
    for name in ("Cargo.toml", "README.md", "THIRD_PARTY_NOTICES.md"):
        (project / name).write_text(f"v1.6.1 {base}\n")
    script = Path(".github/scripts/check_upstream.py")
    (project / script.parent).mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[1] / script, project / script)
    git(project, "add", ".")
    git(project, "commit", "-qm", "vendored")

    moved = old.with_suffix("") / "replay.rs"
    moved.parent.mkdir()
    old.unlink()
    moved.write_text(source.replace(fixture, "../" + fixture))
    config.write_text("cursor: true\n")
    (crates / SKIN).mkdir()
    (crates / SKIN / "Cargo.toml").write_text(
        "[package]\nversion.workspace = true\nedition.workspace = true\n"
    )
    git(upstream, "add", ".")
    git(upstream, "commit", "-qm", "release")
    git(upstream, "tag", "v1.7.0")
    latest = git(upstream, "rev-parse", "HEAD")

    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    output = subprocess.check_output([sys.executable, str(script), "--prepare"], cwd=project)
    assert "::notice title=Upstream update::固定版本 v1.6.1" in output.decode("utf-8")
    assert not local.exists()
    assert (vendor / moved.relative_to(crates)).read_text() == "// local\n" + source.replace(
        fixture, "../assets/test-fixtures/"
    )
    assert (vendor / CORE / "assets/shared_config.yml").read_text() == config.read_text()
    assert (vendor / SKIN / "LICENSE").read_text() == "MIT\n"
    for name in (CORE, CLI, SKIN):
        manifest = tomllib.loads((vendor / name / "UPSTREAM.toml").read_text(encoding="utf-8"))
        assert manifest["revision"] == latest
        assert (
            tomllib.loads((vendor / name / "Cargo.toml").read_text())["package"]["version"]
            == "1.7.0"
        )
    assert "tag=v1.7.0" in (tmp_path / "output").read_text()
