.. SPDX-License-Identifier: Apache-2.0

.. _ref-simulator-device-recipes:

Simulator and device recipes
============================

A machine composes a vHost and device instances. A simulator can implement several
devices, and a device can have several simulator implementations. Selecting a
simulator does not select a device model or a guest image.

Directories and ownership
-------------------------

.. list-table::
   :header-rows: 1

   * - Resource
     - Owns
   * - ``resources/vhosts/``
     - Guest machine and connection contract, executable targets and boot settings.
   * - ``resources/simulators/<name>/``
     - Source, build implementation, runtime entry and model input interface.
   * - ``resources/devices/<category>/<device>/``
     - Identity, model data, firmware, device initialization and parameter constraints.
   * - ``resources/images/recipes/``
     - OS, kernel, packages, provisioning inputs and exported image files.
   * - ``tests/recipes/``
     - Workloads, guest execution and result expectations.

The QEMU simulator build is shared by vHosts and QEMU device models. MI300X and
MI455X are device resources; neither is a property of the common builder. A
machine selects the device implementation and image explicitly. The guest driver
must understand the selected device.

Simulator recipes
-----------------

``resources/simulators/<name>/recipe.toml`` uses ``schema = 1``. Simulator
identifiers contain 1 to 48 ASCII letters, digits, underscores or hyphens; there
is no common list of backend names.

.. list-table::
   :header-rows: 1

   * - Field
     - Meaning
   * - ``source.path``
     - Workspace-relative source directory. A submodule gitlink or an in-repository source tree identifies its revision.
   * - ``build.entry``
     - Python implementation in this simulator directory.
   * - ``build.config`` / ``build.binary``
     - Backend-defined build configuration and primary output filename. The filename may use ``{host_arch}``.
   * - ``build.output``
     - Optional output directory under ``build/``. Otherwise the directory is ``build/<name>/<host_arch>/<config>/``.
   * - ``build.arguments`` / ``build.inputs`` / ``build.files``
     - Default compiler arguments, additional build inputs in the simulator directory, and additional output files or directories (with a trailing ``/``).
   * - ``runtime.entry``
     - Optional runtime entry in the simulator directory. Native executables can receive model files directly.
   * - ``runtime.binary`` / ``runtime.needs_source`` / ``runtime.shutdown``
     - Optional runtime interpreter (such as ``python3``), whether runtime requires the source tree, and shutdown mode (``lifeline`` or ``poweroff``).

Build
~~~~~

The common builder loads ``build.entry`` and calls
``build(recipe, output, jobs, arguments, targets)``. The backend owns the build
system and interprets output targets. gem5 uses SCons; rocjitsu uses CMake; QEMU
configures all required guest executable targets in one build. Device model
files are runtime inputs and are excluded from simulator compilation keys.

.. code-block:: bash

   just build-simulator gem5 1
   just build-simulator rocjitsu
   just build-simulator qemu 4 --target=qemu-system-riscv64
   python3 -m resources.simulators.cli inspect rocjitsu

Builds use ``scripts/host/dev.sh``. ``COSIM_ENV=host`` and
``COSIM_ENV=container`` select the execution environment. ``build-gem5``,
``build-rocjitsu`` and ``build-qemu`` are named command shortcuts using the same
recipe implementations. ``GEM5_BUILD_DIR`` remains a legacy gem5 shortcut;
the generic build command accepts ``--output``.

Launch
~~~~~~

A device recipe's ``runtime.command`` renders the argument array. ``config`` is
its device YAML, ``entry`` is the optional simulator entry, and ``model_file`` is
the selected device-owned model input. A native backend can use ``model_file``
directly without a wrapper. ``runtime.binary`` selects the executed program,
including an interpreter when necessary.

The launcher derives ``COSIM_SIMULATOR_BINARY`` from the simulator build recipe.
An interpreter-based entry uses it to find the compiled implementation.
gem5 executes its entry with the gem5 executable; that entry owns instantiation
and the event loop. rocjitsu's Python entry combines the model JSON with PCI
identity and executes the compiled simulator.

Model input
~~~~~~~~~~~

The device recipe's ``model`` field selects a real file in the device directory.
The simulator interprets it. gem5 model modules export
``add_arguments(parser, recipe)`` and ``build(args)``. rocjitsu consumes JSON; its entry reads the device-owned YAML model and
generates that JSON while ``device.toml`` owns PCI IDs.
The runtime writes the combined JSON into the session's device directory, so
its effective configuration is retained with the logs.

Device recipes
--------------

``device.toml`` uses ``schema = 1``. Its ``[pci]`` table owns shared identity
and the ROM path; optional ``[compute]`` declares target ISA and build flags
(``isa``, ``hipflags``); optional ``[guest]`` declares the runtime guest
initialization script (``initialize``), firmware/config files (``files``) and
environment variables to unset (``unset``). The implementation YAML uses
topology ``version: 1`` and a ``recipe`` mapping:

.. list-table::
   :header-rows: 1

   * - Field
     - Meaning
   * - ``simulator``
     - Reference to the simulator build/runtime recipe.
   * - ``kind`` / ``runtime.command`` / ``ready_log``
     - Launch arguments and readiness contract.
   * - ``model``
     - Model input filename in this device directory.
   * - ``defaults``
     - Instance defaults, including regions and guest hints.
   * - ``parameters`` / ``requirements``
     - Allowed overrides and constraints on parameters, memory maps and regions.

The optional ``checks`` mapping belongs to the concrete device implementation.
``checks.commands`` lists native command argument arrays, and ``checks.sources``
declares their source/file dependencies. CI executes them through the selected
development environment once per device implementation/configuration, with ``COSIM_DEVICE_CONTEXT``
containing the resolved device JSON. Two devices sharing a simulator do not
inherit each other's model checks. Instance overrides cannot remove these checks.

Composition applies identity, implementation defaults and machine overrides.
Instances cannot replace identity or recipe-selected entry/model files. Paths
reject parent traversal and escaping symlinks. Different devices can reference
the same simulator while keeping separate model files and identities. Each
instance launches one process; build dependencies are deduplicated.
By default a device backend exposes one device per instance; a multi-device
backend declares its per-instance limit in ``requirements.max_devices``.
Multi-device instances default to ``<stem>-<index>.sock`` naming, and can
optionally override it with ``runtime.socket`` using ``socket``, ``index`` and
``count``; the command receives per-card sockets and memory regions in
``devices``.

Selection and builds
--------------------

The Rust resolver expands imports and templates. ``inspect`` exposes that same
result to the build and CI planners, without checking assets or launching:

.. code-block:: bash

   just run-cli inspect resources/machines/ubuntu-mi455x.yaml
   just build-all --machine resources/machines/ubuntu-mi455x.yaml --dry-run
   just build-all --machine resources/machines/ubuntu-mi455x.yaml

``just build-all`` builds the two-GPU rocjitsu machine by default.
Use ``--machine`` to select other machines. Repeat it to combine dependencies.

The preview includes the
source modules inferred from boot files, disks, device ROM/model references and
simulator/image declarations, including image-free machines. Backend
names can optionally constrain the selection, for example
``just build-all gem5 rocjitsu --machine <first> --machine <second>``.
The planner initializes selected source modules and builds each simulator once
for the union of required outputs, followed by the selected guest images.
Workload compilation belongs to test recipes and is separate from system builds.

Using rocjitsu
--------------

``resources/machines/ubuntu-mi455x.yaml`` selects Ubuntu 24.04 and one MI455X.
This resolves to ``ubuntu/24.04/x86_64/rocm/10.3+hip``. Changing the device
entry to ``{use: mi455x, devices: 2}`` exposes two GPUs through two VFIO-user
sockets in one rocjitsu process and adds the ``rccl`` component to the image.

In ``mi455x-pair.yaml``, QEMU attaches both GPUs to one PCIe switch.
The guest runs one RCCL process per GPU and accesses peer VRAM through PCIe
BAR mappings. The AllReduce test checks each rank's result and requires
``via P2P/IPC`` data channels. Inspect ``committed fabric effects`` in
``session/m0/gpu/output.log`` for the peer reads and writes executed by
rocjitsu's functional Infinity Fabric model. These records alone do not
establish native xGMI use in the guest. For per-request evidence, add
``args: {extra: [--fabric-effect-trace]}`` to the device entry and check
for ``dropped=0``. Four ranks need more guest RAM. The four-GPU AllReduce
run used ``memory: 14G``.

.. code-block:: bash

   just build-all --machine resources/machines/mi455x-pair.yaml
   just test-machine resources/machines/mi455x-pair.yaml

MI455X discovery tables,
initialization script and IMU generator are declared in
``resources/devices/gpu/mi455x/device.toml`` under ``[guest]`` and injected at
runtime so OS images remain device-free.

.. code-block:: bash

   just build-all --machine resources/machines/ubuntu-mi455x.yaml
   just run-topology resources/machines/ubuntu-mi455x.yaml
   just test-regression build/mi455x-regression \
       build/images/ubuntu/24.04/x86_64/rocm/10.3+hip \
       ubuntu-mi455x

The selected source is the pinned ``third_party/rocm-systems`` submodule.
The build uses ``emulation/rocjitsu`` and writes the executable under
``build/rocjitsu/<host_arch>/Release/``. The MI455X model YAML lives in the
resource directory, with the upstream MIT notice in ``docs/NOTICE.md``; it is not
copied from the build tree at runtime. CMake/toolchain requirements belong to
the simulator implementation and are supplied by the shared development image.

.. _sim-rocm-ernic:

Using rocm-ernic
------------------

``nic/ionic/rocm-ernic`` exports an ionic RNIC through the existing vfio-user
adapter. The single-machine example is ``resources/machines/ionic.yaml``;
the pair is ``resources/clusters/ionic-2.yaml``. Device ``args.backend``
selects the native transport: ``loopback`` by default, or
``tcp:manager:listen:5000`` and ``tcp:worker:127.0.0.1:5000`` for the pair
(additional flags can be forwarded through ``args.extra``).
Concurrent sessions should use different ports.

Guests need at least four online CPUs and matching kernel, ionic DKMS and
rdma-core provider versions. The NIC-only examples resolve to
``ubuntu/26.04/x86_64/base/1+rdma`` with the kernel and provider versions pinned
upstream. The mixed machine in ``resources/machines/mi300x-ionic.yaml`` uses the
same recipe with AMD firmware, HIP and RCCL. See :ref:`ref-vhost-image-recipe` for
selection rules.

The mixed guest uses Ubuntu's HIP toolchain and AMD's ROCr 7.1 release for
Noble. When KFD reports zero GPU caches, the Ubuntu 26.04 build of ROCr
triggers an assertion during a cache size query.

.. code-block:: bash

   just build-all --machine resources/clusters/ionic-2.yaml
   just test-machine resources/clusters/ionic-2.yaml
   just test-machine resources/clusters/mi300x-ionic-2x1.yaml --dry-run

A single guest can install the NIC drivers. The RDMA test requires at least
two machines and uses ``ibv_rc_pingpong -c`` to verify RC transfers and receive
buffers. When RDMA endpoints are published, the cross-machine ``rccl`` test
runs across all cluster GPUs and checks both the AllReduce sum and the
``NET/IB`` transport. See :ref:`contrib-ci` for the endpoint contract.

The mixed pair allocates 12 GiB of guest RAM per machine to accommodate
unpacking multi-architecture GPU kernels during RCCL initialization.
With 4 GiB of simulated VRAM per machine, the two pools need about 32 GiB.

Related pages
-------------

- vHost images: :doc:`vhost_image_recipe`
- Launch contracts: :doc:`device_adapters`
- Topology fields: :doc:`topology_schema`
- CI and test recipes: :ref:`contrib-ci`
