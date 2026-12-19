# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path
import tempfile
import os
import subprocess
import unittest
from unittest.mock import patch

from resources.execution import (
    dependencies,
    inspect,
    select_backends,
    sources,
    topology_files,
    targets,
)


class ExecutionPlanTests(unittest.TestCase):
    def test_dependency_selection_uses_resolved_models_and_images(self):
        topology = {
            "machines": [
                {
                    "vhost": {
                        "model": "vm",
                        "image": {"recipe": "os/1/riscv64/tt/1"},
                    },
                    "devices": [
                        {"model": "tt-fixture", "recipe": "device/a"},
                        {"model": "tt-fixture", "recipe": "device/a"},
                    ],
                },
                {
                    "vhost": {"model": "vm", "image": None},
                    "devices": [{"model": "other", "recipe": "device/b"}],
                },
            ]
        }
        self.assertEqual(
            dependencies(topology),
            {
                "simulators": ["other", "tt-fixture", "vm"],
                "images": ["os/1/riscv64/tt/1"],
            },
        )

    def test_test_sources_can_be_inferred_before_the_submodule_is_present(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            regressions = root / "tests/regressions"
            regressions.mkdir(parents=True)
            from unittest.mock import patch

            suite = root / "tests/recipes/tt"
            suite.mkdir(parents=True)
            (suite / "recipe.toml").write_text("""entry="run.sh"
[files]
kernels="third_party/vendor-tests/kernels"
[[workloads]]
name="matrix"
source="third_party/vendor-tests/kernels/matrix.py"
pass_pattern="verified"
""")
            (suite / "run.sh").write_text("true")
            (root / "machine.yaml").write_text("version: 1")
            (regressions / "prepare.sh").write_text("true")
            (regressions / "tt-case.toml").write_text(
                'machine="machine.yaml"\nprepare="prepare.sh"\n'
                'suite="tt"\nshutdown="lifeline"\n'
            )
            (root / ".gitmodules").write_text(
                '[submodule "tests"]\npath=third_party/vendor-tests\n'
                "url=example.invalid/tests\n"
            )
            with patch(
                "resources.execution.inspect",
                return_value={"inputs": [], "machines": []},
            ):
                self.assertEqual(
                    sources(root, regressions=["tt-case"]),
                    ["third_party/vendor-tests"],
                )

    def test_image_free_machine_initializes_device_and_boot_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [
                "vm",
                "tt-model",
                "tt-pci",
                "vendor-firmware",
                "vendor-boot",
                "unrelated",
            ]
            (root / ".gitmodules").write_text(
                "".join(
                    f'[submodule "{name}"]\npath=third_party/{name}\n'
                    f"url=example.invalid/{name}\n"
                    for name in paths
                )
            )
            topology = {
                "inputs": [],
                "machines": [
                    {
                        "vhost": {
                            "model": "vm",
                            "image": None,
                            "program": {"binary": str(root / "build/vm")},
                            "boot": {
                                "kernel": str(
                                    root / "third_party/vendor-boot/kernel"
                                ),
                                "initrd": None,
                            },
                            "disks": [],
                        },
                        "devices": [
                            {
                                "model": "tt-model",
                                "recipe": "tt/card/native",
                                "program": {"binary": str(root / "build/tt")},
                                "adapter": {},
                                "pci": {
                                    "rom": str(
                                        root
                                        / "third_party/vendor-firmware/card.rom"
                                    )
                                },
                            }
                        ],
                    }
                ],
            }
            from types import SimpleNamespace
            from unittest.mock import patch

            with patch(
                "resources.execution.simulator_recipe",
                side_effect=lambda _, name: SimpleNamespace(
                    sources=tuple(
                        root / "third_party" / item
                        for item in ([name, "tt-pci"] if name == "tt-model" else [name])
                    )
                ),
            ):
                selected = sources(root, topologies=[topology])
            self.assertEqual(
                selected,
                [
                    "third_party/tt-model",
                    "third_party/tt-pci",
                    "third_party/vendor-boot",
                    "third_party/vendor-firmware",
                    "third_party/vm",
                ],
            )

    def test_public_dry_run_includes_the_selected_device_rom_source(self):
        result = subprocess.check_output(
            [
                "just",
                "build-all",
                "--machine",
                "resources/machines/gem5-aarch64.yaml",
                "--dry-run",
            ],
            text=True,
            env={**os.environ, "COSIM_ENV": "host"},
        )
        self.assertEqual(
            json.loads(result)["sources"],
            [
                "third_party/gem5",
                "third_party/gem5-resources",
                "third_party/qemu",
            ],
        )

    def test_target_names_do_not_depend_on_build_directory_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "resources/simulators/tt"
            library.mkdir(parents=True)
            (library / "build.py").write_text("")
            (library / "recipe.toml").write_text(
                'schema=1\n[source]\npath="source"\n[build]\nentry="build.py"\n'
                'config="default"\nbinary="model"\noutput="build/tt"\n[runtime]\n'
            )
            physical = root / "actual-build"
            physical.mkdir()
            (root / "build").symlink_to(physical, target_is_directory=True)
            topology = {
                "machines": [
                    {
                        "vhost": {"model": "vm", "program": {"binary": "vm"}},
                        "devices": [
                            {
                                "model": "tt",
                                "program": {
                                    "binary": str(
                                        root / "build/tt/other-target"
                                    )
                                },
                            }
                        ],
                    }
                ]
            }
            self.assertEqual(
                targets(topology, "tt", root), ["model", "other-target"]
            )
            wrapped = {
                "machines": [
                    {
                        "vhost": {"model": "vm", "program": {"binary": "vm"}},
                        "devices": [
                            {
                                "model": "tt",
                                "program": {
                                    "binary": "python3",
                                    "env": {
                                        "COSIM_SIMULATOR_BINARY": str(
                                            root / "build/tt/wrapped-target"
                                        )
                                    },
                                },
                            }
                        ],
                    }
                ]
            }
            self.assertEqual(
                targets(wrapped, "tt", root), ["model", "wrapped-target"]
            )

    def test_backend_menu_discovers_new_recipes_and_explicit_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("alpha", "tt-fixture"):
                path = root / "resources/simulators" / name
                path.mkdir(parents=True)
                (path / "recipe.toml").write_text("")
            self.assertEqual(
                select_backends(root, ["tt-fixture"], None), ["tt-fixture"]
            )
            messages = []
            self.assertEqual(
                select_backends(root, [], lambda _: "2", messages.append),
                ["tt-fixture"],
            )
            self.assertIn("tt-fixture", "".join(messages))
            with self.assertRaisesRegex(ValueError, "explicit"):
                select_backends(root, [], None)
            with self.assertRaisesRegex(ValueError, "unknown"):
                select_backends(root, ["gem5"], None)

    def test_inspect_cache_tracks_overlay_content_and_host_arch(self):
        workspace = Path(__file__).resolve().parents[2]
        env = {**os.environ, "COSIM_ENV": "host"}
        subprocess.run(
            [
                "scripts/host/dev.sh",
                "cargo",
                "build",
                "--locked",
                "-p",
                "cosim-cli",
                "--bin",
                "cosim",
            ],
            cwd=workspace,
            env=env,
            check=True,
        )
        launcher = workspace / "build/cargo/host/debug/cosim"
        machine = workspace / "resources/machines/single-gpu.yaml"
        with tempfile.TemporaryDirectory() as directory:
            overlay = Path(directory) / "overlay.yaml"
            overlay.write_text(
                "version: 1\nmachines:\n  - id: m0\n"
                "    vhost: {memory: 4G, cpus: 2}\n"
            )
            first = inspect(
                machine, workspace, launcher=launcher, overlays=[overlay]
            )
            self.assertEqual(first["machines"][0]["vhost"]["memory"], 4 << 30)
            overlay.write_text(
                "version: 1\nmachines:\n  - id: m0\n"
                "    vhost: {memory: 3G, cpus: 1}\n"
            )
            second = inspect(
                machine, workspace, launcher=launcher, overlays=[overlay]
            )
            self.assertEqual(second["machines"][0]["vhost"]["memory"], 3 << 30)
            self.assertEqual(second["machines"][0]["vhost"]["cpus"], 1)

            with patch.dict(os.environ, {"COSIM_HOST_ARCH": "x86_64"}):
                x86 = inspect(
                    machine, workspace, launcher=launcher, overlays=[overlay]
                )
            with patch.dict(os.environ, {"COSIM_HOST_ARCH": "aarch64"}):
                arm = inspect(
                    machine, workspace, launcher=launcher, overlays=[overlay]
                )
            self.assertIn(
                "/x86_64/",
                x86["machines"][0]["devices"][0]["program"]["binary"],
            )
            self.assertIn(
                "/aarch64/",
                arm["machines"][0]["devices"][0]["program"]["binary"],
            )

    def test_runtime_only_sources_skip_build_only_simulator_submodules(self):
        workspace = Path(__file__).resolve().parents[2]
        self.assertEqual(
            sources(
                workspace, simulators=["qemu", "rocjitsu"], runtime_only=True
            ),
            [],
        )
        self.assertEqual(
            sources(workspace, simulators=["qemu", "gem5"], runtime_only=True),
            ["third_party/gem5"],
        )

    def test_output_shared_libraries_respects_rpath_runpath_and_symlinks(self):
        from resources.simulators.recipe import output_shared_libraries

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            bin_dir = output / "bin"
            lib_dir = output / "lib"
            alt_dir = output / "alt"
            for subdir in (bin_dir, lib_dir, alt_dir):
                subdir.mkdir(parents=True)
            app = bin_dir / "sim"
            lib_a = lib_dir / "liba.so"
            lib_b = lib_dir / "libb.so"
            lib_path = alt_dir / "libdirect.so.1.0"
            lib_link = alt_dir / "libdirect.so.1"
            for path in (app, lib_a, lib_b, lib_path):
                path.write_bytes(b"\x7fELF")
            lib_link.symlink_to(lib_path.name)

            # DT_RPATH on app is inherited by liba.so (no RPATH/RUNPATH),
            # discovering libb.so; path-qualified DT_NEEDED with $ORIGIN
            # preserves the symlink key instead of renaming to the target.
            mapping = {
                app.resolve(): (
                    ["liba.so", "$ORIGIN/../alt/libdirect.so.1"],
                    ["$ORIGIN/../lib"],
                    [],
                ),
                lib_a.resolve(): (["libb.so"], [], []),
                lib_b.resolve(): ([], [], []),
                lib_path.resolve(): ([], [], []),
            }
            with patch(
                "resources.simulators.recipe._elf_dynamic",
                side_effect=lambda path: mapping[path],
            ):
                found = output_shared_libraries(output, [app])
            self.assertEqual(
                sorted(found),
                ["alt/libdirect.so.1", "lib/liba.so", "lib/libb.so"],
            )

            # With DT_RUNPATH present, DT_RPATH on the same binary is ignored.
            mapping_precedence = {
                app.resolve(): (
                    ["liba.so"],
                    ["$ORIGIN/../lib"],
                    ["$ORIGIN/../alt"],
                ),
                lib_a.resolve(): ([], [], []),
            }
            with patch(
                "resources.simulators.recipe._elf_dynamic",
                side_effect=lambda path: mapping_precedence[path],
            ):
                self.assertEqual(output_shared_libraries(output, [app]), {})

            # Library DT_RUNPATH overrides inherited DT_RPATH from app.
            alt_b = alt_dir / "libb.so"
            alt_b.write_bytes(b"\x7fELF")
            mapping_runpath = {
                app.resolve(): (["liba.so"], ["$ORIGIN/../lib"], []),
                lib_a.resolve(): (["libb.so"], [], ["$ORIGIN/../alt"]),
                lib_b.resolve(): ([], [], []),
                alt_b.resolve(): ([], [], []),
            }
            with patch(
                "resources.simulators.recipe._elf_dynamic",
                side_effect=lambda path: mapping_runpath[path],
            ):
                found = output_shared_libraries(output, [app])
            self.assertEqual(sorted(found), ["alt/libb.so", "lib/liba.so"])

            # Cross-directory symlink depending on target $ORIGIN must fail.
            link = bin_dir / "liblink.so"
            link.symlink_to(lib_dir / "liba.so")
            mapping_symlink = {
                lib_a.resolve(): (["libb.so"], [], ["$ORIGIN"]),
                lib_b.resolve(): ([], [], []),
            }
            with patch(
                "resources.simulators.recipe._elf_dynamic",
                side_effect=lambda path: mapping_symlink[path],
            ):
                with self.assertRaisesRegex(
                    ValueError, "cross-directory symlink"
                ):
                    output_shared_libraries(output, [link])


if __name__ == "__main__":
    unittest.main()
