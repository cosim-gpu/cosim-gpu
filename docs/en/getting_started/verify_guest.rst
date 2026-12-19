.. SPDX-License-Identifier: Apache-2.0

.. _gs-verify-guest:

Verify the guest
================

Verify the default two-GPU rocjitsu machine from the host.

.. code-block:: bash

   just test-machine

The runner mounts the MI455X assets, runs ``initialize.sh`` and exercises the
RCCL collectives suite (``all_reduce``, ``broadcast``, ``reduce``,
``all_gather``, ``reduce_scatter`` and ``send_recv``) while verifying
``via P2P/IPC`` data channels. The single-GPU ``hip`` suite is auto-selected on
single-GPU topologies. MI455X uses the ``gfx1250-strict`` compilation target. The
manual steps below apply specifically to the gem5 MI300X example.

Runtime device initialization
-----------------------------

OS images stay device-free and blacklist ``amdgpu`` at boot. After the guest
boots, execute ``resources/devices/gpu/<device>/initialize.sh`` for the
attached device (the regression runner stages and runs it automatically over
9p). For MI300X:

1. Copy ``$COSIM_DEVICE_DIR/ip_discovery`` to
   ``/usr/lib/firmware/amdgpu/ip_discovery.bin``.
2. On ``x86_64``, write ``$COSIM_DEVICE_DIR/rom`` to the VGA ROM area at
   physical address ``0xC0000`` and verify the PCI option ROM.
3. Remove the runtime modprobe blacklist and load ``amdgpu`` with fixed
   parameters.
4. Check that every matching AMD PCI device is bound to ``amdgpu`` and
   ``/dev/kfd`` exists; exit non-zero otherwise.

When bringing up a manual serial session, run the device initialization script
or follow :ref:`sim-guest-driver` to write the ROM and run ``modprobe``.

Check the GPU and ROCm
----------------------

.. code-block:: bash

   dmesg | grep -i amdgpu | tail -20
   lspci -d 1002:
   rocm-smi
   rocminfo | head -40

Expected results: ``lspci`` lists the AMD device, ``rocm-smi`` reports
device ``0x74a0`` and ``rocminfo`` names the agent ``gfx942``. A number of
fence fallback timer warnings during load are normal: they are the DRM
timeout fallback used while probing ring buffers.

First HIP program
-----------------

Create a vector addition program inside the guest:

.. code-block:: cpp

   #include <hip/hip_runtime.h>
   #include <cstdio>

   __global__ void vec_add(int *a, int *b, int *c, int n) {
       int i = blockIdx.x * blockDim.x + threadIdx.x;
       if (i < n) c[i] = a[i] + b[i];
   }

   int main() {
       const int N = 4;
       int ha[N] = {1, 2, 3, 4};
       int hb[N] = {10, 20, 30, 40};
       int hc[N] = {0};

       int *da, *db, *dc;
       hipMalloc(&da, N * sizeof(int));
       hipMalloc(&db, N * sizeof(int));
       hipMalloc(&dc, N * sizeof(int));
       hipMemcpy(da, ha, N * sizeof(int), hipMemcpyHostToDevice);
       hipMemcpy(db, hb, N * sizeof(int), hipMemcpyHostToDevice);

       vec_add<<<1, N>>>(da, db, dc, N);

       hipMemcpy(hc, dc, N * sizeof(int), hipMemcpyDeviceToHost);
       printf("Result: %d %d %d %d\n", hc[0], hc[1], hc[2], hc[3]);

       bool pass = (hc[0] == 11 && hc[1] == 22 && hc[2] == 33 && hc[3] == 44);
       printf("%s\n", pass ? "PASSED!" : "FAILED!");
       hipFree(da); hipFree(db); hipFree(dc);
       return pass ? 0 : 1;
   }

Save it as ``/tmp/vec_add.cpp``, then compile and run:

.. code-block:: bash

   /opt/rocm/bin/hipcc --offload-arch=gfx942 -o /tmp/vec_add /tmp/vec_add.cpp
   /tmp/vec_add

Expected output:

.. code-block:: text

   Result: 11 22 33 44
   PASSED!

.. warning::

   ``--offload-arch`` must be ``gfx942``. If the compiler reports a missing
   ROCm device library, check that ``/opt/rocm/lib`` exists first.

Manual driver recovery
----------------------

Only use the manual steps when bringing up an interactive session without the
regression runner or when reloading the driver. With ``COSIM_DEVICE_DIR``
pointing at the staged MI300X assets (``rom`` and ``ip_discovery``), run in
order:

.. code-block:: bash

   mkdir -p /usr/lib/firmware/amdgpu
   cp "$COSIM_DEVICE_DIR/ip_discovery" /usr/lib/firmware/amdgpu/ip_discovery.bin
   dd if="$COSIM_DEVICE_DIR/rom" of=/dev/mem bs=1k seek=768 count=128
   rm -f /run/modprobe.d/*blacklist*
   modprobe amdgpu ip_block_mask=0x67 ppfeaturemask=0 dpm=0 audio=0 \
       ras_enable=0 discovery=2

.. warning::

   The ``dd`` step must run before ``modprobe``; otherwise the driver BIOS
   discovery chain fails and crashes with a NULL dereference in
   ``amdgpu_atom_parse_data_header``. ``ip_block_mask`` must be ``0x67`` to
   disable the unmodeled PSP and SMU; ``0x6f`` causes a kernel panic.

Parameter meanings, ROM details and more known issues are documented in
:ref:`Guest driver requirements <sim-guest-driver>`,
:ref:`Guest parameters <ref-guest-parameters>` and
:ref:`Known issues <ref-known-issues>`.

Related pages
-------------

- :doc:`first_session`
- :doc:`next_steps`
- :ref:`Guest driver requirements <sim-guest-driver>`
- :ref:`Guest parameters <ref-guest-parameters>`
- :ref:`Known issues <ref-known-issues>`
