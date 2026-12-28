"""Check for a stable renderer release and optionally prepare its update."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import tomllib

STABLE_TAG = re.compile(r"refs/tags/v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
CORE = "osu-beatmap-preview-core"
CLI = "osu-beatmap-preview-cli"
SKIN = "osu-beatmap-preview-skin"
CRATES = (CORE, CLI, SKIN)


def vendor_tree(git: list[str], revision: str) -> str:
    """Map upstream paths to the vendored layout before comparing the two releases."""
    with TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))

        def run(*args: str, data: bytes | None = None) -> bytes:
            return subprocess.check_output([*git, *args], env=env, input=data)

        run("read-tree", f"{revision}:crates")
        config = run("rev-parse", f"{revision}:assets/shared_config.yml").strip().decode()
        run(
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{config},{CORE}/assets/shared_config.yml",
        )

        # A moved Rust source file may change the number of ../ components.
        # Normalise both sides so Git can merge the move with local edits.
        web = "../osu-beatmap-preview-web/test/fixtures/"
        try:
            paths = run("grep", "--cached", "-lzF", web, "--", f"{CORE}/src/*.rs")
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:  # git grep returns 1 when nothing matches.
                raise
            paths = b""
        for path in paths.decode().split("\0")[:-1]:
            source = run("show", f":{path}")
            source = source.replace(web.encode(), b"assets/test-fixtures/")
            blob = run("hash-object", "-w", "--stdin", data=source).strip().decode()
            run("update-index", "--cacheinfo", f"100644,{blob},{path}")
        return run("write-tree").strip().decode()


def prepare_update(root: Path, repository: str, current: str, revision: str, tag: str) -> None:
    git = ["git", "-C", str(root)]
    remote_ref = "refs/upstream-check/latest"
    subprocess.run(
        [
            *git,
            "fetch",
            "--no-tags",
            "--depth=1",
            repository,
            revision,
            f"+refs/tags/{tag}:{remote_ref}",
        ],
        check=True,
        timeout=180,
    )
    latest = subprocess.check_output(
        [*git, "rev-parse", f"{remote_ref}^{{commit}}"], text=True
    ).strip()
    diff = subprocess.check_output(
        [
            *git,
            "diff",
            "--binary",
            "--find-renames",
            vendor_tree(git, revision),
            vendor_tree(git, latest),
            "--",
            *CRATES,
        ],
    )
    if diff:
        subprocess.run([*git, "apply", "--3way", "--directory=vendor"], input=diff, check=True)

    # The CLI gained a local path dependency on the skin crate in v1.7.0.
    skin = root / "vendor" / SKIN
    if not (skin / "UPSTREAM.toml").exists():
        (skin / "LICENSE").write_bytes(subprocess.check_output([*git, "show", f"{latest}:LICENSE"]))
        (skin / "UPSTREAM.toml").write_text(
            f'repository = "{repository}"\nrevision = "{latest}"\nversion = "{tag[1:]}"\n'
            'license = "MIT"\nchanges = ["固定 crate 版本及 MIT 许可证"]\n',
            encoding="utf-8",
            newline="\n",
        )

    paths = [root / name for name in ("Cargo.toml", "README.md", "THIRD_PARTY_NOTICES.md")]
    paths.extend(
        root / "vendor" / crate / name
        for crate in CRATES
        for name in ("Cargo.toml", "UPSTREAM.toml")
    )
    for path in paths:
        original = path.read_text(encoding="utf-8")
        updated = (
            original.replace(revision, latest)
            .replace(f"`{revision[:7]}`", f"`{latest[:7]}`")
            .replace(f"v{current}", tag, 1)
            .replace(f'version = "{current}"', f'version = "{tag[1:]}"')
        )
        if path == skin / "Cargo.toml":
            updated = updated.replace("version.workspace = true", f'version = "{tag[1:]}"')
            updated = updated.replace(
                "edition.workspace = true", 'edition = "2021"\nlicense = "MIT"'
            )
        if updated != original:
            path.write_text(updated, encoding="utf-8", newline="\n")


def main() -> None:
    # Redirected stdout on Windows can default to cp1252, even on GitHub runners.
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    manifests = [
        tomllib.loads((root / "vendor" / crate / "UPSTREAM.toml").read_text(encoding="utf-8"))
        for crate in CRATES
        if crate != SKIN or (root / "vendor" / SKIN).exists()
    ]
    core = manifests[0]
    for field in ("repository", "version", "revision"):
        if any(manifest[field] != core[field] for manifest in manifests[1:]):
            raise SystemExit(f"Vendored crates' upstream {field} differ.")

    repository = core["repository"]
    current = tuple(map(int, core["version"].split(".")))
    remote = subprocess.run(
        ["git", "ls-remote", "--refs", "--tags", repository, "v*"],
        stdout=subprocess.PIPE,
        check=True,
        text=True,
        timeout=45,
    )
    versions = [
        tuple(map(int, match.groups()))
        for line in remote.stdout.splitlines()
        if (match := STABLE_TAG.fullmatch(line.split("\t", 1)[1]))
    ]
    if not versions:
        raise SystemExit("No stable upstream version tags found.")

    latest = max(versions)
    tag = "v" + ".".join(map(str, latest))
    message = f"固定版本 v{core['version']}，上游最新稳定版本 {tag}。"
    if latest > current:
        message += " 发现上游更新。"
        if os.getenv("GITHUB_ACTIONS") == "true":
            print(f"::notice title=Upstream update::{message}")
    print(message)

    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(f"{message}\n\n[查看上游标签]({repository}/tree/{tag})\n")

    if latest > current and args.prepare:
        prepare_update(root, repository, core["version"], core["revision"], tag)
        if output := os.getenv("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write(f"tag={tag}\ncurrent=v{core['version']}\nrepository={repository}\n")


if __name__ == "__main__":
    main()
