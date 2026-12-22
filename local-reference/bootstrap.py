"""Materialize Horus's explicitly selected Git source packages."""
import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "skills" / "horus"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def bootstrap(destination):
    destination = Path(destination).resolve()
    packages = json.loads((ROOT / "pin-lock.json").read_bytes())["skills"]
    packages.update(json.loads((ROOT / "constellation-lock.json").read_bytes())["skills"])
    for name, package in packages.items():
        pending = []
        for relative, record in package["files"].items():
            path = destination / name / relative
            if path.is_file():
                if hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]:
                    raise ValueError(f"Existing dependency differs from Git pin: {name}/{relative}")
            else:
                pending.append((relative, record, path))
        if not pending:
            print(f"Verified {name}@{package['commit']}")
            continue
        url = package["repo"]
        if not url.startswith("https://"):
            url = "https://github.com/" + url
        with tempfile.TemporaryDirectory(prefix="horus-pin-") as temporary:
            checkout = Path(temporary)
            git(checkout, "init", "--quiet")
            git(checkout, "fetch", "--no-tags", "--depth=1", url, package["commit"])
            actual = git(checkout, "rev-parse", "FETCH_HEAD").decode().strip()
            if actual != package["commit"]:
                raise ValueError(f"Git returned a different revision for {name}")
            for relative, record, path in pending:
                raw = git(checkout, "show", f"{actual}:{record['source_path']}")
                if hashlib.sha256(raw).hexdigest() != record["sha256"]:
                    raise ValueError(f"Git source differs from frozen digest: {name}/{relative}")
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(raw)
        print(f"Imported {name}@{actual}")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / "dependencies")
    args = parser.parse_args()
    print(bootstrap(args.directory))
