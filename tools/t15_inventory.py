"""Inventory the locally built Workbench, with payload and lockfile provenance."""

import argparse
import hashlib
import importlib.metadata
import json
import platform
import tomllib
from pathlib import Path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tree(root):
    return {
        path.relative_to(root).as_posix(): {"bytes": path.stat().st_size, "sha256": digest(path)}
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def python_components(core):
    site = core / "Lib/site-packages"
    components = []
    for dist in importlib.metadata.distributions(path=[str(site)]):
        files = dist.files or ()
        record = next((dist.locate_file(file) for file in files if file.name == "RECORD"), None)
        license_files = [
            str(file).replace("\\", "/") for file in files
            if "/licenses/" in str(file).replace("\\", "/") or file.name.upper().startswith("LICENSE")
        ]
        components.append({
            "name": dist.metadata["Name"],
            "version": dist.version,
            "requires": dist.requires or [],
            "license_expression": dist.metadata.get("License-Expression"),
            "license_files": license_files,
            "license_classifiers": [
                label for label in dist.metadata.get_all("Classifier", [])
                if label.startswith("License ::")
            ],
            "project_urls": dist.metadata.get_all("Project-URL", []),
            "wheel_metadata": dist.read_text("WHEEL"),
            "record_sha256": digest(record) if record and record.is_file() else None,
        })
    return sorted(components, key=lambda item: item["name"].casefold())


def locks(source, cargo, frontend):
    base = source / "desktop/workbench"
    files = [base / "src-tauri/Cargo.lock", base / "package-lock.json", source / "pyproject.toml"]
    crates = tomllib.loads(files[0].read_text(encoding="utf-8"))["package"]
    for crate in crates:
        pattern = f'{crate["name"]}-{crate["version"]}/Cargo.toml'
        manifest = next((cargo / "registry/src").glob(f"*/{pattern}"), None)
        if manifest:
            metadata = tomllib.loads(manifest.read_text(encoding="utf-8"))["package"]
            crate["license"] = metadata.get("license")
            crate["license_file"] = metadata.get("license-file")
            crate["repository"] = metadata.get("repository")
    npm = json.loads(files[1].read_text(encoding="utf-8"))["packages"]
    for relative, entry in npm.items():
        manifest = frontend / relative / "package.json"
        if manifest.is_file():
            entry["license"] = json.loads(manifest.read_text(encoding="utf-8")).get("license")
    return {
        "sha256": {path.relative_to(source).as_posix(): digest(path) for path in files},
        "cargo_lock_packages": crates,
        "npm_lock_packages": npm,
    }


def component_manifest(args):
    files = tree(args.path)
    files.pop("release.json", None)
    write(args.path / "release.json", {
        "component": args.component,
        "version": args.version,
        "protocol": 1,
        "event_schema": 1,
        "data_contract": "respecth-vnext-1",
        "files": {key: item["sha256"] for key, item in files.items()},
    })


def annotate_native_owners(core, native):
    """Resolve actual installed DLL paths against their managed wheel records."""
    core = core.resolve()
    for dist in importlib.metadata.distributions(path=[str(core / "Lib/site-packages")]):
        for file in dist.files or ():
            if file.suffix.lower() not in {".dll", ".pyd", ".exe"}:
                continue
            path = dist.locate_file(file).resolve()
            if not path.is_relative_to(core):
                continue
            target = "managed/core/0.1.0/" + path.relative_to(core).as_posix()
            if target in native:
                native[target].setdefault("wheel_owners", []).append({
                    "name": dist.metadata["Name"], "version": dist.version,
                    "record_path": str(file).replace("\\", "/"),
                })
    for key, item in native.items():
        if item.get("wheel_owners"):
            item["wheel_owners"].sort(key=lambda owner: owner["name"].casefold())
            item["source"] = "managed wheel RECORD"
        elif key.startswith("managed/core/0.1.0/Lib/site-packages/"):
            item["source"] = "managed site-packages without a matching wheel RECORD"
        elif key.startswith("managed/core/0.1.0/"):
            item["source"] = "CPython 3.13.3 embeddable distribution"


def inventory(args):
    payload = tree(args.install)
    staged = tree(args.core)
    core_prefix = "managed/core/0.1.0/"
    installed_core = {
        key.removeprefix(core_prefix): item for key, item in payload.items()
        if key.startswith(core_prefix)
    }
    native_suffix = {".dll", ".pyd", ".exe"}
    native = {
        key: {**item, "source": "sealed managed core" if key.startswith(core_prefix)
              else "Tauri Windows Release or generated uninstaller"}
        for key, item in payload.items()
        if Path(key).suffix.lower() in native_suffix
    }
    annotate_native_owners(args.core, native)
    write(args.output, {
        "format": "pyteck.workbench.release-inventory.v1",
        "baseline": "b04eace86e10087bb251bc5170e524d603d0d89a",
        "host": platform.platform(),
        "managed_cpython": {"version": "3.13.3", "architecture": "x64", "license": "PSF-2.0",
                            "source": "revalidated T08.5-R3 managed distribution",
                            "license_file": core_prefix + "LICENSE.txt"},
        "distribution_locks": locks(args.source, args.cargo, args.frontend),
        "python_distributions": python_components(args.core),
        "installed_files": payload,
        "installed_bytes": sum(item["bytes"] for item in payload.values()),
        "installed_core_matches_staged": staged == installed_core,
        "native_payload": native,
        "artifacts": {path.name: {"sha256": digest(path), "bytes": path.stat().st_size}
                      for path in args.artifact},
        "host_evidence": json.loads(args.evidence.read_text(encoding="utf-8-sig")),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("component")
    command.add_argument("component", choices=["shell", "core"])
    command.add_argument("version")
    command.add_argument("path", type=Path)
    command.set_defaults(run=component_manifest)
    command = commands.add_parser("inventory")
    for field in ("source", "cargo", "frontend", "core", "install", "evidence", "output"):
        command.add_argument(f"--{field}", required=True, type=Path)
    command.add_argument("--artifact", action="append", type=Path, default=[])
    command.set_defaults(run=inventory)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()

