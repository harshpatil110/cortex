"""Audit declared runtime dependencies, excluding legacy environment extras.

Run with the backend interpreter: python audit_runtime.py
No findings are ignored. The exit code is pip-audit's exit code.
"""

import importlib.metadata
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def runtime_dependencies():
    project = tomllib.loads(Path(__file__).with_name("pyproject.toml").read_text())
    pending = []
    for raw in project["project"]["dependencies"]:
        requirement = Requirement(raw)
        if requirement.marker is None or requirement.marker.evaluate():
            pending.append(requirement)
    visited = set()
    versions = {}
    while pending:
        requirement = pending.pop()
        name = canonicalize_name(requirement.name)
        state = (name, frozenset(requirement.extras))
        if state in visited:
            continue
        visited.add(state)
        distribution = importlib.metadata.distribution(name)
        if requirement.specifier and distribution.version not in requirement.specifier:
            raise RuntimeError(
                f"Installed {name} does not satisfy {requirement.specifier}"
            )
        versions[name] = distribution.version
        for raw in distribution.requires or []:
            dependency = Requirement(raw)
            if dependency.marker is None or any(
                dependency.marker.evaluate({"extra": extra})
                for extra in (requirement.extras or {""})
            ):
                pending.append(dependency)
    return versions


def main():
    dependencies = runtime_dependencies()
    print(f"Auditing {len(dependencies)} declared runtime dependencies", flush=True)
    with tempfile.TemporaryDirectory(prefix="cortex-runtime-audit-") as directory:
        requirements = Path(directory) / "requirements.txt"
        requirements.write_text(
            "\n".join(
                f"{name}=={version}" for name, version in sorted(dependencies.items())
            )
            + "\n"
        )
        return subprocess.call(
            [
                sys.executable,
                "-m",
                "pip_audit",
                "--no-deps",
                "--disable-pip",
                "--requirement",
                str(requirements),
            ]
        )


if __name__ == "__main__":
    sys.exit(main())
