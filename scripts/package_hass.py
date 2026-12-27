"""Собирает ZIP интеграции, исключая кэш Python и локальные артефакты."""

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "custom_components" / "yajarvis"
MANIFEST = SOURCE / "manifest.json"


def main() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    version = manifest["version"]
    release_dir = ROOT / "releases" / "HomeAssistant" / version
    archive_path = release_dir / "yajarvis-home-assistant.zip"
    files = {
        str(Path("yajarvis") / path.relative_to(SOURCE)).replace("\\", "/"): path.read_bytes()
        for path in sorted(SOURCE.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }
    if archive_path.exists():
        try:
            with ZipFile(archive_path) as existing:
                unchanged = set(existing.namelist()) == set(files) and all(
                    existing.read(name) == content for name, content in files.items()
                )
        except Exception as error:
            raise SystemExit(f"Cannot validate existing release {archive_path}: {error}") from error
        if unchanged:
            print(f"Unchanged release already exists: {archive_path}")
            return
        raise SystemExit(f"Sources changed but release already exists: {archive_path}; bump manifest version first")
    release_dir.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive_path, "w", compression=ZIP_DEFLATED, compresslevel=9) as output:
        for name, content in files.items():
            output.writestr(name, content)
    print(f"Created {archive_path}")


if __name__ == "__main__":
    main()
