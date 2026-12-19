.. SPDX-License-Identifier: Apache-2.0

.. _sim-ttsim:

TTSim and Wormhole
==================

Runtime path
------------

``ubuntu-wormhole`` runs Linux in the common QEMU vHost. A separate device
QEMU loads ``libttsim.so`` and exports one Wormhole PCI device over vfio-user.
The guest uses the official tt-kmd driver; the simulator library runs on the Host.

The simulator recipe pins two upstream Git submodules. The primary source
``third_party/ttsim`` supplies the Wormhole library. The extra source
``third_party/ttsim-qemu`` provides QEMU with the PCI model already integrated.
Both revisions participate in cache selection and regression provenance.
The device process builds out of tree and ships with its private libraries.
The entry point locates the library through ``COSIM_SIMULATOR_BINARY``, without
a source checkout or a fixed working directory. The launcher checks both the
launch log marker and vfio-user socket; the marker alone is not a compute result.

Build and verification
----------------------

Run these commands on a Linux x86_64 Host with the project build prerequisites.
KVM image construction and regression require access to ``/dev/kvm``; use sudo
for those commands when needed. Choose a fresh regression output directory.
The common CI discovers dependencies through the ``ubuntu-wormhole`` profile.

.. code-block:: bash

   just build-all --machine resources/machines/ubuntu-wormhole.yaml --dry-run
   just test-machine resources/machines/ubuntu-wormhole.yaml --dry-run
   just build-simulator qemu 3
   just build-simulator ttsim 3
   just build-cosim
   just test-regression-models ubuntu-wormhole
   just build-guest-image ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre
   just test-regression build/wormhole-001 \
       build/images/ubuntu/24.04/x86_64/tt-kmd/2.13.1-pre ubuntu-wormhole

``ubuntu-wormhole.yaml`` declares ``ubuntu/24.04/x86_64`` and resolves the
``tt-kmd/2.13.1-pre`` image and ``ttsim`` test suite from the device's
``tt-kmd/wormhole`` capability. The software-stack image installs only the pinned kernel, tt-kmd and matching
UAPI header. Driver loading belongs to the device recipe. The test suite compiles
``brisc_add.c`` in the guest, so test edits do not require image rebuilds.
The test configures TLB windows through ``/dev/tenstorrent/0``, writes an RV32
program to tile (1,1), releases BRISC and checks ordinary addition, zero and
32-bit wraparound for results 42, 0 and 1. Only correct completion flags and
values produce ``TTSIM_COMPUTE_PASS`` with exit status 0. The common runner also
requires successful execution and session cleanup.

Boundaries and dependencies
---------------------------

This recipe selects one Wormhole chip. BAR2 is the model's fixed 1 MiB; BAR0 and BAR4
are 512 MiB and 32 MiB. TT-Metalium, TTNN, Tensix tensor execution, multiple chips
and DMA stress are not covered. A BRISC integer result does not validate the full
floating-point model, performance or cycle accuracy.

The library uses the upstream x86-64-v3 target, requiring AVX2 and FMA.
The recipe runs make.py in a temporary source tree under the build output
so that generated files stay out of the TTSim submodule.

Wormhole sets ``pci.root_bus = true`` to attach directly to the Q35 root bus.
This avoids a bridge window too large for the 32-bit PCI aperture when the
upstream model exposes non-prefetchable BARs. Other devices default to a
dedicated root port.

The common vHost QEMU lacks the TTSim device, so a separate device build
is still required. Both upstream checkouts remain unpatched. The model
checks start the device from a relocated artifact before guest regression.
