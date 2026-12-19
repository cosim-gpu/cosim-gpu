# SPDX-License-Identifier: Apache-2.0

"""Regression scenarios bind a machine topology to a workload suite."""

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

from resources.simulators.recipe import relative


def contained(root: Path, value: str, *, required=True) -> Path:
    path = (root / relative(value)).resolve()
    if not path.is_relative_to(root.resolve()) or (
        required and not path.exists()
    ):
        raise ValueError(f"missing or escaping recipe input: {value}")
    return path


@dataclass(frozen=True)
class Regression:
    name: str
    machine: Path
    overlays: tuple[Path, ...]
    prepare: Path | None
    entry: Path
    files: dict[str, Path]
    workloads: list[dict]
    environment: dict[str, str]
    unset: list[str]
    shutdown: str | None
    inputs: list[Path]
    min_machines: int = 1
    network: bool = False


def list_regressions(workspace: Path) -> list[str]:
    directory = workspace / "tests/regressions"
    if not directory.is_dir():
        return []
    return sorted(
        path.stem for path in directory.glob("*.toml") if path.is_file()
    )


def regression_path(workspace: Path, name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise ValueError(f"invalid regression identifier: {name!r}")
    root = (workspace / "tests/regressions").resolve()
    path = (root / f"{name}.toml").resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"unknown regression: {name}")
    return path


def load_regression(workspace: Path, name: str) -> Regression:
    return load_profile(workspace, regression_path(workspace, name))


def load_suite_regression(
    workspace: Path, machine: Path, suite: str
) -> Regression:
    workspace = workspace.resolve()
    machine_rel = machine.resolve().relative_to(workspace).as_posix()
    return _build_regression(
        workspace,
        suite,
        {"machine": machine_rel, "suite": suite},
        workspace,
    )


def gpu_count(machine: dict) -> int:
    return sum(
        len(device["devices"]) for device in machine["devices"]
        if (device.get("compute") or {}).get("isa")
    )


def matching_suites(workspace: Path, machines: list[dict]) -> list[str]:
    """Every guest running the suite must meet its local requirements."""
    fewest_gpus = min(map(gpu_count, machines), default=0)
    total_gpus = sum(map(gpu_count, machines))
    matches = []
    specs = {}
    for path in sorted((workspace / "tests/recipes").glob("*/recipe.toml")):
        spec = tomllib.loads(path.read_text())
        required = set(spec.get("requires", ()))
        if not required or len(machines) < spec.get("min_machines", 1):
            continue
        if fewest_gpus < spec.get("min_gpus", 0):
            continue
        if total_gpus < spec.get("min_total_gpus", 0):
            continue
        if all(required <= machine["software"] for machine in machines):
            name = path.parent.name
            matches.append(name)
            specs[name] = spec
    matched = set(matches)
    return [
        name for name in matches
        if not (set(specs[name].get("superseded_by", ())) & matched)
    ]


def load_profile(workspace: Path, profile: Path) -> Regression:
    workspace = workspace.resolve()
    data = tomllib.loads(profile.read_text())
    return _build_regression(
        workspace, profile.stem, data, profile.parent, profile_input=profile
    )


def _build_regression(
    workspace: Path,
    profile_name: str,
    data: dict,
    base_dir: Path,
    *,
    profile_input: Path | None = None,
) -> Regression:
    required = {"machine", "suite"}
    optional = {"overlays", "prepare", "shutdown", "environment", "unset"}
    if not required <= set(data) or set(data) - required - optional:
        raise ValueError("invalid regression profile fields")
    library = workspace / "tests/recipes"
    directory = library / relative(data["suite"])
    if not directory.resolve().is_relative_to(library.resolve()):
        raise ValueError("suite escapes test library")
    suite_file = contained(directory, "recipe.toml")
    suite = tomllib.loads(suite_file.read_text())
    if set(suite) - {
        "entry", "files", "workloads", "environment", "unset",
        "requires", "min_gpus", "min_total_gpus", "superseded_by",
        "min_machines", "network",
    }:
        raise ValueError("unknown test suite fields")
    superseded = suite.get("superseded_by", [])
    if not isinstance(superseded, list) or any(
        not isinstance(item, str) for item in superseded
    ):
        raise ValueError("superseded_by must be a list of suite names")
    network = suite.get("network", False)
    if type(network) is not bool:
        raise ValueError("network must be a boolean")
    workloads = suite["workloads"]
    names = set()
    inputs = (
        [suite_file]
        if profile_input is None
        else [profile_input, suite_file]
    )
    for workload in workloads:
        if set(workload) != {"name", "source", "pass_pattern"}:
            raise ValueError("workload requires name, source and pass_pattern")
        name = workload["name"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or name in names:
            raise ValueError("invalid or duplicate workload name")
        names.add(name)
        inputs.append(contained(workspace, workload["source"], required=False))
        if not workload["pass_pattern"]:
            raise ValueError("workload requires a result expectation")
        re.compile(workload["pass_pattern"])
    if not workloads:
        raise ValueError("test suite must select workloads")
    files = {}
    for destination, source in suite["files"].items():
        relative(destination)
        files[destination] = contained(workspace, source, required=False)
    environment = {
        **suite.get("environment", {}),
        **data.get("environment", {}),
    }
    unset = sorted(set(suite.get("unset", []) + data.get("unset", [])))
    if set(unset) & set(environment):
        raise ValueError("environment variable cannot be set and unset")
    for name, value in environment.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or not isinstance(
            value, str
        ):
            raise ValueError("invalid test environment")
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in unset):
        raise ValueError("invalid unset environment variable")
    shutdown = data.get("shutdown")
    if shutdown is not None and shutdown not in {"lifeline", "poweroff"}:
        raise ValueError("shutdown must be lifeline or poweroff")
    raw_overlays = data.get("overlays", [])
    if not isinstance(raw_overlays, list) or any(
        not isinstance(item, str) for item in raw_overlays
    ):
        raise ValueError("overlays must be a list of relative paths")
    overlays = tuple(contained(base_dir, item) for item in raw_overlays)
    machine = contained(workspace, data["machine"])
    prepare = (
        contained(base_dir, data["prepare"])
        if data.get("prepare")
        else None
    )
    entry = contained(directory, suite["entry"])
    extra_inputs = [machine, *overlays, entry]
    if prepare is not None:
        extra_inputs.append(prepare)
    return Regression(
        profile_name,
        machine,
        overlays,
        prepare,
        entry,
        files,
        workloads,
        environment,
        unset,
        shutdown,
        inputs + extra_inputs,
        suite.get("min_machines", 1),
        network,
    )
