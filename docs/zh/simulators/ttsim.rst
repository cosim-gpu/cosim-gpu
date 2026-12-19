.. SPDX-License-Identifier: Apache-2.0

.. _sim-ttsim:

TTSim 与 Wormhole
==================

运行链路
--------

``ubuntu-wormhole`` 使用公共 QEMU 运行 Linux，独立设备 QEMU 加载
``libttsim.so``，通过 vfio-user 提供单芯片 Wormhole PCI 设备。
来宾安装官方 tt-kmd 驱动；模拟器共享库只在宿主加载。

模拟器配方通过两个 Git 子模块固定上游版本。主源码 ``third_party/ttsim``
提供 Wormhole 模拟库，附加源码 ``third_party/ttsim-qemu`` 自带 PCI 设备模型。
两个版本都参与缓存判断和回归来源记录。设备 QEMU 在源码树外构建，
构建包包含模拟库和 QEMU 私有库。
运行入口通过 ``COSIM_SIMULATOR_BINARY`` 定位库，无须源代码树或固定工作目录。
启动器同时检查启动日志和 vfio-user socket；启动日志本身不代表计算通过。

构建与验证
----------

在具备项目构建依赖的 Linux x86_64 宿主运行以下命令。
KVM 镜像构建与回归需要访问 ``/dev/kvm``；无权限时可用 sudo 执行相应命令。
每次回归使用新的输出目录。通用 CI 通过 ``ubuntu-wormhole`` 回归声明自动发现依赖。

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

``ubuntu-wormhole.yaml`` 仅声明 ``ubuntu/24.04/x86_64``，由设备的
``tt-kmd/wormhole`` 能力自动推导出 ``tt-kmd/2.13.1-pre`` 镜像与 ``ttsim``
测试套件。驱动栈镜像只安装固定内核、tt-kmd 与匹配 UAPI 头文件；设备配方负责加载驱动。
测试套件在来宾编译 ``brisc_add.c``，无需为测试修改重建镜像。
用例通过 ``/dev/tenstorrent/0`` 配置 TLB、向 tile (1,1) 写入 RV32 程序，
释放 BRISC 并检查普通加法、零和 32 位回绕的结果为 42、0、1。
只有完成标志与数值均正确才输出 ``TTSIM_COMPUTE_PASS`` 并返回 0；
通用 runner 还要求成功退出与会话清理。

边界与依赖
----------

本配方固定单芯片 Wormhole。
BAR2 使用模型固定的 1 MiB，BAR0/4 分别为 512 MiB/32 MiB。
没有验证 TT-Metalium、TTNN、Tensix 张量运算、多卡或 DMA 压力。
BRISC 整数测试不能证明完整浮点模型、性能或周期精度。

模拟库采用上游默认的 x86-64-v3 编译目标，宿主需支持 AVX2 和 FMA。
配方在构建输出目录内创建临时源码树并运行 make.py，避免将生成文件写入
TTSim 子模块。

Wormhole 通过 ``pci.root_bus = true`` 直接连接 Q35 根总线，
避免上游模型的非预取 BAR 所需的桥窗口超出 32 位 PCI 地址空间。
其他设备默认仍通过独立根端口连接。

公共 vHost QEMU 未包含 TTSim 设备，因此仍需单独构建设备 QEMU。
两个上游源码树均无需应用补丁。设备检查会在来宾回归前从迁移后的构建包启动设备。
