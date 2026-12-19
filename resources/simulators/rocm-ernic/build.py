# SPDX-License-Identifier: Apache-2.0

"""Build the RNIC against the libvfio-user revision pinned by upstream."""

import os
import subprocess


def build(recipe, output, jobs, arguments, targets):
    if targets != ["rocm-ernic"]:
        raise ValueError(f"unsupported rocm-ernic build outputs: {targets}")
    pins = dict(
        line.split("=", 1)
        for line in (
            recipe.source / "ci/images/builder/pins.env"
        ).read_text().splitlines()
        if line and not line.startswith("#")
    )
    dependency = output / "_deps/libvfio-user"
    source = dependency / "source"
    prefix = dependency / "install"
    revision = pins["LIBVFIO_USER_COMMIT"]
    if not (source / ".git").exists():
        source.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", str(source)], check=True)
    current = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        capture_output=True, text=True,
    )
    if current.returncode or current.stdout.strip() != revision:
        subprocess.run([
            "git", "-C", str(source), "fetch", "--depth", "1",
            pins["LIBVFIO_USER_REPO"], revision,
        ], check=True)
        subprocess.run([
            "git", "-C", str(source), "checkout", "--detach", revision,
        ], check=True)
    build_dir = dependency / "build"
    subprocess.run([
        "meson", "setup", *(["--reconfigure"] if build_dir.exists() else []),
        str(build_dir), str(source), "--prefix", str(prefix), "--libdir", "lib",
        "--buildtype", "release",
    ], check=True)
    subprocess.run([
        "meson", "compile", "-C", str(build_dir), "-j", str(jobs),
    ], check=True)
    subprocess.run(["meson", "install", "-C", str(build_dir)], check=True)
    environment = {
        **os.environ,
        "PKG_CONFIG_PATH": str(prefix / "lib/pkgconfig")
        + os.pathsep + os.environ.get("PKG_CONFIG_PATH", ""),
    }
    subprocess.run([
        "cmake", "-S", str(recipe.source), "-B", str(output), "-G", "Ninja",
        "-DCMAKE_BUILD_TYPE=" + recipe.config,
        "-DCMAKE_PREFIX_PATH=" + str(prefix),
        "-DCMAKE_BUILD_RPATH_USE_ORIGIN=ON", "-DBUILD_TESTING=OFF",
        "-DERNIC_BUILD_P4=ON", *arguments,
    ], env=environment, check=True)
    subprocess.run([
        "cmake", "--build", str(output), "--parallel", str(jobs),
        "--target", "rocm-ernic",
    ], check=True)
