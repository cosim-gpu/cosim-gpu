# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from resources.execution import inspect
from resources.images.recipe import list_recipes, load_recipe
from resources.regression import (
    list_regressions, load_suite_regression, matching_suites,
)
from scripts.ci.run_regression import (
    Inputs,
    cluster_environment,
    guest_context,
    prepare,
    resolve_regression,
    runtime_environment,
    runtime_overlay,
)
from scripts.ci.runtime_artifact import ROOT


def _debug_launcher() -> Path:
    launcher = ROOT / "build/cargo/host/debug/cosim"
    if not launcher.is_file():
        subprocess.run(
            ["just", "run-cli", "--version"],
            cwd=ROOT,
            env={**os.environ, "COSIM_ENV": "host"},
            check=True,
            stdout=subprocess.DEVNULL,
        )
    return launcher


def _discover_recipe_for_arch(architecture: str) -> str:
    for identifier in list_recipes(ROOT):
        if load_recipe(ROOT, identifier).architecture == architecture:
            return identifier
    raise AssertionError(
        f"no OS image recipe found for architecture {architecture!r}"
    )


def _copy_recipe_tree(workspace: Path, recipe_id: str) -> None:
    source = load_recipe(ROOT, recipe_id)
    destination = workspace / "resources/images/recipes" / recipe_id
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source.directory, destination)
    for path in source.provision_files.values():
        if not path.is_file():
            continue
        target = workspace / path.relative_to(ROOT)
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _expected_runtime_environment(profile, resolved):
    expected_env = {}
    expected_unset = set()
    expected_shutdown = profile.shutdown
    for machine in resolved["machines"]:
        for device in machine["devices"]:
            compute = device.get("compute") or {}
            if compute.get("isa"):
                expected_env.setdefault("COSIM_TEST_GPU_ISA", compute["isa"])
            if compute.get("hipflags"):
                expected_env.setdefault(
                    "COSIM_TEST_HIPFLAGS", compute["hipflags"]
                )
            guest = device.get("guest") or {}
            expected_unset.update(guest.get("unset", ()))
            if (
                expected_shutdown is None
                and device.get("shutdown") == "poweroff"
            ):
                expected_shutdown = "poweroff"
    expected_env.update(profile.environment)
    expected_unset.update(profile.unset)
    expected_unset -= set(expected_env)
    return expected_env, sorted(expected_unset), expected_shutdown or "lifeline"


class RegressionProfileTests(unittest.TestCase):
    def test_default_and_cluster_share_the_same_rocjitsu_node(self):
        default = json.loads(subprocess.check_output(
            ["just", "export", "json"], cwd=ROOT, text=True
        ))
        cluster = inspect(ROOT / "resources/clusters/mi455x-2x2.yaml")
        self.assertEqual(len(default["machines"]), 1)
        self.assertEqual(len(cluster["machines"]), 2)
        for node in [*default["machines"], *cluster["machines"]]:
            gpu, = node["devices"]
            self.assertEqual(
                (gpu["model"], len(gpu["devices"])), ("rocjitsu", 2)
            )
            self.assertIn("rccl", node["vhost"]["image"]["recipe"])
        first, second = cluster_environment(cluster["machines"]).values()
        self.assertEqual(first["COSIM_TEST_GPU_OFFSET"], "0")
        self.assertEqual(second["COSIM_TEST_GPU_OFFSET"], "2")
        self.assertEqual(second["COSIM_TEST_GPU_TOTAL"], "4")
        self.assertEqual(first["COSIM_TEST_IP"], second["COSIM_TEST_ROOT_IP"])
        self.assertNotEqual(first["COSIM_TEST_MAC"], second["COSIM_TEST_MAC"])

    def test_rdma_requires_two_machines_even_with_two_local_nics(self):
        guest = {"devices": [{"devices": [0, 1]}], "software": {"rdma"}}
        self.assertNotIn("rdma", matching_suites(ROOT, [guest]))
        self.assertIn("rdma", matching_suites(ROOT, [guest, guest]))

    def test_rccl_selects_local_and_remote_collectives_independently(self):
        def node(count, *software):
            return {
                "devices": [{
                    "compute": {"isa": "test"}, "devices": list(range(count)),
                }],
                "software": set(software),
            }

        single = node(1, "rccl", "rdma")
        many = node(8, "rccl")
        self.assertNotIn("rccl", matching_suites(ROOT, [single]))
        self.assertNotIn("rccl", matching_suites(ROOT, [node(8, "hip")]))
        self.assertEqual(matching_suites(ROOT, [many]), ["rccl"])
        self.assertEqual(matching_suites(ROOT, [many, many]), ["rccl"])
        self.assertEqual(
            matching_suites(ROOT, [single, single]), ["rccl", "rdma"]
        )
        pair = node(2, "rccl", "rdma")
        self.assertEqual(
            matching_suites(ROOT, [pair, pair]),
            ["rccl", "rdma"],
        )
        self.assertEqual(
            matching_suites(ROOT, [node(1, "hip", "rccl")]), ["hip"]
        )
        self.assertEqual(matching_suites(ROOT, [node(8, "hip")]), ["hip"])
        self.assertEqual(
            matching_suites(ROOT, [node(1, "hip"), node(1, "hip")]), ["hip"]
        )
        self.assertEqual(
            matching_suites(ROOT, [node(2, "hip", "rccl")]), ["rccl"]
        )
        self.assertEqual(
            matching_suites(
                ROOT, [node(1, "hip", "rccl"), node(1, "hip", "rccl")]
            ),
            ["rccl"],
        )

    def test_isolated_guests_cannot_pass_a_pair_test(self):
        with tempfile.TemporaryDirectory() as name:
            session = Path(name)
            machines = []
            for mid in ("a", "b"):
                machines.append({"id": mid, "devices": [{"id": "nic"}]})
                nic = session / mid / "nic"
                nic.mkdir(parents=True)
                (nic / "guest.json").write_text(json.dumps({
                    "endpoints": [{"type": "rdma", "domain": mid}]
                }))
            with self.assertRaisesRegex(ValueError, "no peer"):
                guest_context({"machines": machines}, session)

    def test_guest_context_allocates_unique_ports_for_multi_nic_pairs(self):
        with tempfile.TemporaryDirectory() as name:
            session = Path(name)
            machines = [
                {"id": mid, "devices": [{"id": "nic0"}, {"id": "nic1"}]}
                for mid in ("m0", "m1")
            ]
            for mid in ("m0", "m1"):
                for dev in ("nic0", "nic1"):
                    path = session / mid / dev
                    path.mkdir(parents=True)
                    (path / "guest.json").write_text(json.dumps({
                        "endpoints": [{
                            "type": "rdma",
                            "domain": "shared",
                            "gid": f"fe80::{mid}:{dev}",
                        }]
                    }))
            jobs = guest_context({"machines": machines}, session)
            server_ports = [job["port"] for job in jobs["m0"]]
            client_ports = [job["port"] for job in jobs["m1"]]
            self.assertEqual(len(server_ports), 4)
            self.assertEqual(len(set(server_ports)), 4)
            self.assertEqual(server_ports, client_ports)
            self.assertTrue(
                all(job["host"] == "10.0.0.1" for job in jobs["m1"])
            )

    def test_load_suite_regression_works_without_profile_file(self):
        profile = load_suite_regression(
            ROOT, ROOT / "resources/clusters/ionic-2.yaml", "rdma"
        )
        self.assertEqual(profile.name, "rdma")
        self.assertTrue(profile.network)
        self.assertEqual(profile.min_machines, 2)

    def test_wormhole_auto_selects_tt_kmd_image_and_ttsim_suite(self):
        topology = inspect(ROOT / "resources/machines/ubuntu-wormhole.yaml")
        machine = topology["machines"][0]
        image_id = machine["vhost"]["image"]["recipe"]
        self.assertEqual(image_id, "ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre")
        recipe = load_recipe(ROOT, image_id)
        self.assertEqual(
            matching_suites(ROOT, [{**machine, "software": recipe.provides}]),
            ["ttsim"],
        )

    def test_runtime_overlay_applies_to_count_expanded_cluster(self):
        launcher = _debug_launcher()
        profile = load_suite_regression(
            ROOT, ROOT / "resources/clusters/cluster-4x8.yaml", "rccl"
        )
        resolved = inspect(profile.machine, ROOT, launcher=launcher)
        recipe = load_recipe(ROOT, "ubuntu/24.04/x86_64/rocm/7.0")
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            overlay_file = root / "runtime-overlay.yaml"
            inputs = Inputs(
                root / "out",
                root / "assets",
                launcher,
                root / "qemu",
                profile.name,
                300,
                300,
            )
            overlay_file.write_text(
                yaml.safe_dump(
                    runtime_overlay(
                        inputs,
                        root / "share",
                        "qcow2",
                        profile,
                        resolved,
                        recipe,
                        root / "session",
                    )
                )
            )
            merged = inspect(
                profile.machine,
                ROOT,
                launcher=launcher,
                overlays=(overlay_file,),
            )
            self.assertEqual(
                [m["id"] for m in merged["machines"]],
                ["m0", "m1", "m2", "m3"],
            )

    def test_preparation_records_selected_qemu_without_requiring_default(self):
        launcher = _debug_launcher()
        fixture_image = _discover_recipe_for_arch("x86_64")
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            _copy_recipe_tree(root, fixture_image)
            vhosts = root / "resources/vhosts"
            vhosts.mkdir(parents=True)
            shutil.copy2(ROOT / "resources/vhosts/qemu.yaml", vhosts)
            simulator = root / "resources/simulators/qemu"
            simulator.mkdir(parents=True)
            shutil.copy2(
                ROOT / "resources/simulators/qemu/recipe.toml", simulator
            )
            (simulator / "build.py").write_text("")
            suite = root / "tests/recipes/fixture"
            suite.mkdir(parents=True)
            (suite / "recipe.toml").write_text(
                'entry="run.sh"\n[files]\n[[workloads]]\nname="test"\n'
                'source="tests/recipes/fixture/run.sh"\npass_pattern="ok"\n'
            )
            (suite / "run.sh").write_text("true\n")
            regressions = root / "tests/regressions"
            regressions.mkdir(parents=True)
            (regressions / "fixture-case.toml").write_text(
                'machine="machine.yaml"\nprepare="prepare.sh"\n'
                'suite="fixture"\nshutdown="lifeline"\n'
            )
            (regressions / "prepare.sh").write_text("true\n")
            (root / "machine.yaml").write_text(
                yaml.safe_dump(
                    {
                        "version": 1,
                        "imports": [str(vhosts / "qemu.yaml")],
                        "machines": [
                            {
                                "id": "m0",
                                "vhost": {
                                    "use": "vhost-x86",
                                    "accel": "tcg",
                                    "image": fixture_image.rsplit("/", 2)[0],
                                },
                            }
                        ],
                    }
                )
            )
            (root / ".gitignore").write_text("build/\n")
            (root / ".gitmodules").write_text("")
            qemu = root / "selected-qemu"
            qemu.write_text("#!/bin/sh\nexit 0\n")
            qemu.chmod(0o755)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "fixture",
                ],
                check=True,
            )
            output = root / "build/result"
            output.mkdir(parents=True)
            inputs = Inputs(
                output,
                root / "verified",
                launcher,
                qemu,
                "fixture-case",
                300,
                300,
            )
            with patch("scripts.ci.run_regression.ROOT", root), patch.dict(
                os.environ, {"COSIM_WORKSPACE": str(root)}
            ), patch(
                "scripts.ci.run_regression.verify_bundle", return_value={}
            ):
                prepare(inputs)
            provenance = json.loads((output / "provenance.json").read_text())
            selector = root / "resources/images/recipes" / fixture_image
            self.assertIn(
                str(selector.parents[1]), provenance["regression"]["files"]
            )
            default = str(root / "build/qemu/qemu-system-x86_64")
            self.assertFalse(Path(default).exists())
            self.assertIn(str(qemu), provenance["binaries"])
            self.assertNotIn(str(qemu), provenance["regression"]["files"])
            self.assertNotIn(default, provenance["binaries"])
            self.assertNotIn(default, provenance["regression"]["files"])

    def test_production_entry_point_works_without_pythonpath(self):
        regressions = list_regressions(ROOT)
        self.assertTrue(regressions)
        result = subprocess.run(
            [
                "just",
                "test-regression",
                "unused-output",
                "unused-assets",
                regressions[0],
                "--help",
            ],
            cwd=ROOT,
            env={**os.environ, "COSIM_ENV": "host", "PYTHONPATH": ""},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--regression", result.stdout)
        self.assertNotIn("--backend", result.stdout)

    def test_each_profile_uses_its_machine_and_device_metadata(self):
        regressions = list_regressions(ROOT)
        self.assertTrue(regressions, "expected at least one regression profile")
        launcher = _debug_launcher()
        for name in regressions:
            with self.subTest(regression=name):
                profile, resolved, _ = resolve_regression(name, launcher)
                self.assertEqual(profile.name, name)
                self.assertTrue(profile.machine.is_file())
                for overlay in profile.overlays:
                    self.assertTrue(overlay.is_file())
                subprocess.run(["bash", "-n", str(profile.entry)], check=True)
                if profile.prepare is not None:
                    subprocess.run(
                        ["bash", "-n", str(profile.prepare)], check=True
                    )
                env, unset, shutdown = runtime_environment(
                    profile, resolved["machines"]
                )
                expected = _expected_runtime_environment(profile, resolved)
                self.assertEqual((env, unset, shutdown), expected)
                for machine in resolved["machines"]:
                    for device in machine["devices"]:
                        guest = device.get("guest") or {}
                        init = guest.get("initialize")
                        if init is not None:
                            self.assertTrue(Path(init).is_file())
                            subprocess.run(["bash", "-n", init], check=True)

    def test_runtime_overlay_preserves_machine_defaults_and_applies_overrides(
        self,
    ):
        regressions = list_regressions(ROOT)
        self.assertTrue(regressions)
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            launcher = _debug_launcher()
            for regression_name in regressions:
                with self.subTest(regression=regression_name):
                    profile, resolved, recipe = resolve_regression(
                        regression_name, launcher
                    )
                    inputs_default = Inputs(
                        output=directory,
                        assets=directory / "verified",
                        launcher=launcher,
                        qemu=directory / "qemu",
                        regression=regression_name,
                        boot_timeout=600,
                        test_timeout=300,
                    )
                    overlay_default = (
                        directory / f"{regression_name}-default.yaml"
                    )
                    overlay_default.write_text(
                        yaml.safe_dump(
                            runtime_overlay(
                                inputs_default,
                                directory,
                                "raw",
                                profile,
                                resolved,
                                recipe,
                            )
                        )
                    )
                    defaults = inspect(
                        profile.machine,
                        launcher=launcher,
                        overlays=[*profile.overlays, overlay_default],
                    )["machines"]
                    inputs = Inputs(
                        output=directory,
                        assets=directory / "verified",
                        launcher=launcher,
                        qemu=directory / "qemu",
                        regression=regression_name,
                        boot_timeout=600,
                        test_timeout=300,
                        memory="3G",
                        cpus=1,
                    )
                    overlay_file = directory / f"{regression_name}.yaml"
                    overlay_file.write_text(
                        yaml.safe_dump(
                            runtime_overlay(
                                inputs,
                                directory,
                                "raw",
                                profile,
                                resolved,
                                recipe,
                            )
                        )
                    )
                    overrides = inspect(
                        profile.machine,
                        launcher=launcher,
                        overlays=[*profile.overlays, overlay_file],
                    )["machines"]
                    for original, default, resolved_override in zip(
                        resolved["machines"], defaults, overrides, strict=True
                    ):
                        for key in ("memory", "cpus"):
                            self.assertEqual(
                                original["vhost"][key], default["vhost"][key]
                            )
                        vhost = resolved_override["vhost"]
                        self.assertIsNone(vhost["image"])
                        self.assertEqual(vhost["memory"], 3 << 30)
                        self.assertEqual(vhost["cpus"], 1)
                        self.assertEqual(
                            vhost["program"]["binary"], str(inputs.qemu)
                        )
                        (disk,) = vhost["disks"]
                        self.assertEqual(disk["format"], "raw")
                        self.assertEqual(
                            disk["source"], str(inputs.assets / "disk")
                        )
                        self.assertEqual(
                            [
                                device["model"]
                                for device in resolved_override["devices"]
                            ],
                            [device["model"] for device in original["devices"]],
                        )
                        if recipe.kernel_file:
                            self.assertEqual(
                                vhost["boot"]["kernel"],
                                str(inputs.assets / recipe.kernel_file),
                            )
                        else:
                            self.assertIsNone(vhost["boot"])


if __name__ == "__main__":
    unittest.main()
