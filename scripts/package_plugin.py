"""Упаковывает бинарник и manifest с корректным Unix mode в YaJarvis ZIP."""

from __future__ import annotations

import argparse
import hashlib
import json
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arch", choices=("arm64", "armv7"), required=True)
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    if not binary.is_file() or binary.name != "yajarvis-ha":
        raise SystemExit("Expected the built yajarvis-ha executable")

    manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
    manifest["arch"] = args.arch
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    binary_bytes = binary.read_bytes()
    release_dir = ROOT / "releases" / "YaJarvis" / manifest["version"]
    output = release_dir / f"jarvis-plugin-{args.arch}.zip"
    if output.exists():
        try:
            with ZipFile(output) as previous:
                previous_entries = previous.namelist()
                unchanged = (
                    set(previous_entries) == {"yajarvis-ha", "plugin.json"}
                    and previous.read("yajarvis-ha") == binary_bytes
                    and previous.read("plugin.json") == manifest_bytes
                    and ((previous.getinfo("yajarvis-ha").external_attr >> 16) & 0o777) == 0o755
                )
        except BadZipFile:
            previous_entries = None
            unchanged = False
        if unchanged:
            print(f"Unchanged release already exists: {output}")
            return
        if previous_entries != [] or output.stat().st_size != 22:
            raise SystemExit(f"Unexpected existing file at release path: {output}")
        print(f"Replacing empty archive left by an interrupted build: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        info = ZipInfo("yajarvis-ha")
        info.create_system = 3
        info.external_attr = (stat.S_IFREG | 0o755) << 16
        archive.writestr(info, binary_bytes)
        manifest_info = ZipInfo("plugin.json")
        manifest_info.create_system = 3
        manifest_info.external_attr = (stat.S_IFREG | 0o644) << 16
        archive.writestr(manifest_info, manifest_bytes)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    print(f"Created {output} SHA256={digest}")


if __name__ == "__main__":
    main()
