# SPDX-License-Identifier: Apache-2.0

"""Build dependencies derived from the launcher's resolved machine topology."""

import argparse
import configparser
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from resources.images.recipe import list_recipes, load_recipe as image_recipe
from resources.simulators.recipe import (
    host_architecture,
    load_recipe as simulator_recipe,
)

ROOT = Path(__file__).resolve().parents[1]
_INSPECT_CACHE: dict[
    tuple[
        Path,
        Path,
        tuple[Path, ...],
        Path | None,
        str,
        str | None,
    ],
    tuple[tuple[tuple[Path, str], ...], dict],
] = {}


def input_signature(path: Path) -> tuple[Path, str]:
    """Hash a file's contents or a directory's entry names."""
    if path.is_file():
        content = path.read_bytes()
    elif path.is_dir():
        content = "\n".join(sorted(p.name for p in path.iterdir())).encode()
    else:
        return (path, "")
    return (path, hashlib.sha256(content).hexdigest())


def _inspect_tracked_files(
    workspace: Path,
    resolved_machine: Path,
    resolved_overlays: tuple[Path, ...],
    resolved_launcher: Path | None,
    result: dict,
) -> list[Path]:
    tracked: set[Path] = {resolved_machine, *resolved_overlays}
    if resolved_launcher is not None:
        tracked.add(resolved_launcher)
    tracked.update(Path(item) for item in result.get("inputs", ()))
    plan = dependencies(result)
    for simulator in plan["simulators"]:
        tracked.add(
            workspace / "resources/simulators" / simulator / "recipe.toml"
        )
    for image in plan["images"]:
        tracked.add(image_recipe(workspace, image).recipe_file)
    for machine in result.get("machines", ()):
        for device in machine.get("devices", ()):
            recipe = device.get("recipe")
            if recipe:
                tracked.add(
                    workspace / "resources/devices" / f"{recipe}.yaml"
                )
                tracked.add(
                    workspace
                    / "resources/devices"
                    / Path(recipe).parent
                    / "device.toml"
                )
    return sorted(tracked)


def inspect(
    machine: Path,
    workspace: Path = ROOT,
    launcher: Path | None = None,
    overlays: tuple[Path, ...] | list[Path] = (),
) -> dict:
    workspace = workspace.resolve()
    resolved_machine = (
        machine if machine.is_absolute() else workspace / machine
    ).resolve()
    resolved_overlays = tuple(
        (path if path.is_absolute() else workspace / path).resolve()
        for path in overlays
    )
    resolved_launcher = launcher.resolve() if launcher else None
    key = (
        workspace,
        resolved_machine,
        resolved_overlays,
        resolved_launcher,
        host_architecture(),
        None if resolved_launcher else os.environ.get("COSIM_ENV"),
    )
    cached = _INSPECT_CACHE.get(key)
    if cached is not None:
        signatures, result = cached
        if all(
            input_signature(path) == (path, digest)
            for path, digest in signatures
        ):
            return copy.deepcopy(result)
    overlay_args = [
        item for path in resolved_overlays for item in ("--overlay", str(path))
    ]
    command = (
        [
            str(resolved_launcher),
            "inspect",
            str(resolved_machine),
            *overlay_args,
        ]
        if resolved_launcher
        else [
            "just",
            "run-cli",
            "inspect",
            str(resolved_machine),
            *overlay_args,
        ]
    )
    result = json.loads(
        subprocess.check_output(command, cwd=workspace, text=True)
    )
    tracked = _inspect_tracked_files(
        workspace,
        resolved_machine,
        resolved_overlays,
        resolved_launcher,
        result,
    )
    signatures = tuple(input_signature(path) for path in tracked)
    _INSPECT_CACHE[key] = (signatures, result)
    return copy.deepcopy(result)


def dependencies(topology: dict) -> dict:
    simulators, images = set(), set()
    for machine in topology["machines"]:
        simulators.add(machine["vhost"]["model"])
        image = machine["vhost"].get("image")
        if image:
            images.add(image["recipe"])
        simulators.update(device["model"] for device in machine["devices"])
    return {"simulators": sorted(simulators), "images": sorted(images)}


def device_backends(topology: dict) -> set[str]:
    return {
        device["model"]
        for machine in topology["machines"]
        for device in machine["devices"]
    }


def _program_binaries(node: dict) -> list[Path]:
    program = node["program"]
    paths = [Path(program["binary"])]
    compiled = program.get("env", {}).get("COSIM_SIMULATOR_BINARY")
    if compiled:
        paths.append(Path(compiled))
    return paths


def targets(
    topology: dict, simulator: str, workspace: Path = ROOT
) -> list[str]:
    recipe = simulator_recipe(workspace, simulator)
    outputs = (
        [recipe.workspace / recipe.output_path]
        if recipe.output_path
        else [
            recipe.workspace / recipe.output(arch)
            for arch in ("x86_64", "aarch64")
        ]
    )
    result = {recipe.binary}
    for machine in topology["machines"]:
        for node in [machine["vhost"], *machine["devices"]]:
            if node["model"] != simulator:
                continue
            for binary in _program_binaries(node):
                if not binary.is_absolute():
                    continue
                for output in outputs:
                    if binary.is_relative_to(output):
                        result.add(binary.relative_to(output).as_posix())
                        break
    return sorted(result)


def topology_files(topology: dict, workspace: Path = ROOT) -> list[Path]:
    files = {Path(name) for name in topology["inputs"]}
    for machine in topology["machines"]:
        vhost = machine["vhost"]
        if vhost["boot"]:
            files.update(
                Path(value)
                for value in (vhost["boot"]["kernel"], vhost["boot"]["initrd"])
                if value
            )
        files.update(Path(disk["source"]) for disk in vhost["disks"])
        for node in [vhost, *machine["devices"]]:
            for binary in _program_binaries(node):
                if binary.is_absolute():
                    files.add(binary)
        for device in machine["devices"]:
            if device["recipe"]:
                files.add(
                    workspace
                    / "resources/devices"
                    / Path(device["recipe"]).parent
                    / "device.toml"
                )
            if device["pci"]["rom"]:
                files.add(Path(device["pci"]["rom"]))
            guest = device.get("guest") or {}
            if guest.get("initialize"):
                files.add(Path(guest["initialize"]))
            files.update(Path(path) for path in guest.get("files", {}).values())
            files.update(
                Path(device["adapter"][name])
                for name in ("config", "entry", "model_file")
                if device["adapter"].get(name)
            )
    return sorted(files)


def available_backends(workspace: Path) -> list[str]:
    return sorted(
        path.parent.name
        for path in (workspace / "resources/simulators").glob("*/recipe.toml")
    )


def select_backends(
    workspace: Path, requested: list[str], reader, display=print
) -> list[str]:
    available = available_backends(workspace)
    if not requested:
        if reader is None:
            raise ValueError(
                "provide explicit backend names outside a terminal"
            )
        for number, name in enumerate(available, 1):
            display(f"{number}. {name}")
        value = reader("Select backend numbers (comma separated, or all): ")
        if value.strip() == "all":
            requested = available
        else:
            try:
                indices = [int(item.strip()) for item in value.split(",")]
                if not indices or any(
                    n < 1 or n > len(available) for n in indices
                ):
                    raise ValueError()
                requested = [available[n - 1] for n in indices]
            except ValueError as error:
                raise ValueError("invalid backend selection") from error
    if not requested or set(requested) - set(available):
        raise ValueError(f"unknown backend selection: {requested}")
    return sorted(set(requested))


def submodule_paths(workspace: Path, files: list[Path]) -> list[str]:
    config = configparser.ConfigParser()
    config.read(workspace / ".gitmodules")
    paths = [config[section]["path"] for section in config.sections()]
    return sorted(
        {
            name
            for name in paths
            for file in files
            if file.resolve().is_relative_to((workspace / name).resolve())
        }
    )


def sources(
    workspace: Path,
    simulators=(),
    images=(),
    files=(),
    regressions=(),
    topologies=(),
    *,
    runtime_only: bool = False,
) -> list[str]:
    from resources.regression import load_regression

    inputs = list(files)
    topologies = list(topologies)
    simulators, images = set(simulators), set(images)
    for name in regressions:
        profile = load_regression(workspace, name)
        inputs.extend([*profile.inputs, *profile.files.values()])
        topologies.append(
            inspect(profile.machine, workspace, overlays=profile.overlays)
        )
    for topology in topologies:
        plan = dependencies(topology)
        simulators.update(plan["simulators"])
        images.update(plan["images"])
        inputs.extend(topology_files(topology, workspace))
        for machine in topology["machines"]:
            for device in machine["devices"]:
                checks = device.get("checks", {})
                inputs.extend(map(Path, checks.get("sources", ())))
    for name in simulators:
        recipe = simulator_recipe(workspace, name)
        if not runtime_only or recipe.runtime_needs_source:
            inputs.extend(recipe.sources)
    for identifier in images:
        recipe = image_recipe(workspace, identifier)
        inputs.extend(recipe.provision_files.values())
    return submodule_paths(workspace, inputs)


def initialize(workspace: Path, paths: list[str]) -> None:
    missing = [
        path for path in paths if not (workspace / path / ".git").exists()
    ]
    if missing:
        subprocess.run(
            ["git", "submodule", "update", "--init", "--recursive", *missing],
            cwd=workspace,
            check=True,
        )


def build_commands(
    topologies: list[dict], workspace: Path = ROOT
) -> list[list[str]]:
    plans = [dependencies(topology) for topology in topologies]
    simulators = sorted({name for plan in plans for name in plan["simulators"]})
    images = sorted({name for plan in plans for name in plan["images"]})
    commands = [["just", "build-cosim"]]
    for name in simulators:
        selected = sorted(
            {
                target
                for topology in topologies
                for target in targets(topology, name, workspace)
            }
        )
        commands.append(
            [
                "just",
                "build-simulator",
                name,
                os.environ.get("JOBS", str(os.cpu_count() or 1)),
                *[f"--target={target}" for target in selected],
            ]
        )
    commands.extend(["just", "build-image", name] for name in images)
    return commands


def main() -> None:
    from resources.regression import (
        list_regressions, load_suite_regression, matching_suites,
    )

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    command = commands.add_parser("inspect")
    command.add_argument("machine", type=Path)
    command = commands.add_parser("test")
    command.add_argument("machine", type=Path)
    command.add_argument("--dry-run", action="store_true")
    command.add_argument("--suite", action="append")
    command.add_argument("--test-timeout", type=int)
    command = commands.add_parser("build")
    command.add_argument("backends", nargs="*")
    command.add_argument("--machine", action="append", type=Path, default=[])
    command.add_argument("--dry-run", action="store_true")
    command = commands.add_parser("sources")
    command.add_argument("--simulator", action="append", default=[])
    command.add_argument("--image", action="append", default=[])
    command.add_argument("--regression", action="append", default=[])
    command.add_argument("--runtime", action="store_true")
    command.add_argument("--all", action="store_true")
    args = parser.parse_args()
    if args.operation == "sources":
        simulators = available_backends(ROOT) if args.all else args.simulator
        images = list_recipes(ROOT) if args.all else args.image
        regressions = list_regressions(ROOT) if args.all else args.regression
        paths = sources(
            ROOT,
            simulators,
            images,
            regressions=regressions,
            runtime_only=args.runtime,
        )
        initialize(ROOT, paths)
        return
    if args.operation == "inspect":
        print(json.dumps(dependencies(inspect(args.machine)), sort_keys=True))
        return
    if args.operation == "test":
        machine = args.machine.resolve().relative_to(ROOT)
        topology = inspect(machine)
        machines = topology["machines"]
        images = dependencies(topology)["images"]
        if len(images) != 1 or any(not m["vhost"]["image"] for m in machines):
            parser.error("regressions require one shared guest image")
        recipe = image_recipe(ROOT, images[0])
        if args.suite:
            suites = list(dict.fromkeys(args.suite))
            for suite in suites:
                load_suite_regression(ROOT, ROOT / machine, suite)
        else:
            suites = matching_suites(ROOT, [
                {**m, "software": recipe.provides} for m in machines
            ])
        plan = {"image": recipe.identifier, "suites": suites}
        print(json.dumps(plan), flush=True)
        if args.dry_run or not suites:
            return
        options = []
        if args.test_timeout is not None:
            options = ["--test-timeout", str(args.test_timeout)]
        output = Path(tempfile.mkdtemp(dir=ROOT / "build", prefix="test-"))
        for suite in suites:
            profile = load_suite_regression(ROOT, ROOT / machine, suite)
            initialize(
                ROOT,
                sources(
                    ROOT,
                    files=[*profile.inputs, *profile.files.values()],
                    topologies=[topology],
                    runtime_only=True,
                ),
            )
            subprocess.run([
                "scripts/host/dev.sh", "python3", "-m",
                "scripts.ci.run_regression", str(output / suite),
                str(recipe.output_path(ROOT)), "--machine", machine.as_posix(),
                "--suite", suite, *options,
            ], cwd=ROOT, check=True)
        return
    machines = args.machine
    if not machines:
        selected = select_backends(
            ROOT, args.backends, input if sys.stdin.isatty() else None
        )
        candidates = []
        for machine in (ROOT / "resources/machines").rglob("*.yaml"):
            topology = inspect(machine)
            backends = device_backends(topology)
            all_simulators = set(dependencies(topology)["simulators"])
            if (backends and backends <= set(selected)) or (
                not backends and all_simulators <= set(selected)
            ):
                candidates.append(machine)
        candidates = sorted(set(candidates))
        if len(candidates) == 1:
            machines = candidates
        elif candidates and sys.stdin.isatty():
            for number, machine in enumerate(candidates, 1):
                print(f"{number}. {machine.relative_to(ROOT)}")
            indices = input("Select machine numbers (comma separated): ")
            for item in indices.split(","):
                number = int(item.strip())
                if number < 1 or number > len(candidates):
                    raise ValueError("invalid machine selection")
                machines.append(candidates[number - 1])
        else:
            raise ValueError(
                "provide --machine explicitly to select devices and guest images"
            )
    topologies = [inspect(machine) for machine in machines]
    resolved = [dependencies(topology) for topology in topologies]
    plan = {
        key: sorted({item for row in resolved for item in row[key]})
        for key in ("simulators", "images")
    }
    actual_devices = set().union(
        *(device_backends(topology) for topology in topologies)
    )
    if args.backends and not (
        set(args.backends) <= set(plan["simulators"])
        and actual_devices <= set(args.backends)
    ):
        raise ValueError(
            "selected machines do not match the requested simulator backends"
        )
    commands = build_commands(topologies)
    selected_sources = sources(ROOT, topologies=topologies)
    print(
        json.dumps(
            {**plan, "sources": selected_sources, "commands": commands},
            indent=2,
        ),
        flush=True,
    )
    if not args.dry_run:
        initialize(ROOT, selected_sources)
        for command in commands:
            subprocess.run(command, cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
