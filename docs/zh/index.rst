.. SPDX-License-Identifier: Apache-2.0

.. _index:

cosim-gpu 文档
==============

cosim-gpu 用 QEMU 运行 Linux 客户机，默认用 rocjitsu 模拟 MI455X。
从 :ref:`单机双卡 <gs-first-session>` 开始，或用 :ref:`双机四卡 <topo-multi-machine>`
运行跨客户机 RCCL 测试。研究 MI300X 的时序行为时可选择 gem5。

.. grid:: 1 1 2 2
   :gutter: 2

   .. grid-item-card:: 快速开始
      :link: getting_started/index
      :link-type: doc

      从环境准备、构建、客户机镜像到第一次联合仿真。

   .. grid-item-card:: 整体架构
      :link: architecture/index
      :link-type: doc

      组件、执行流程、内存模型与 vfio-user 接口。

   .. grid-item-card:: Cosim Launcher
      :link: launcher/index
      :link-type: doc

      Rust 启动器的命令、YAML 流程、会话生命周期与扩展点。

   .. grid-item-card:: 模拟器
      :link: simulators/index
      :link-type: doc

      QEMU 客户机、rocjitsu 多卡功能仿真和 gem5 时序仿真。

   .. grid-item-card:: 拓扑结构与硬件支持
      :link: topology/index
      :link-type: doc

      单机/多机拓扑、machine 目录、host 与 device 支持。

   .. grid-item-card:: 参考与贡献
      :link: reference/index
      :link-type: doc

      schema、参数、版本与已知问题；以及贡献流程。

.. toctree::
   :hidden:
   :maxdepth: 1

   getting_started/index
   architecture/index
   launcher/index
   simulators/index
   topology/index
   reference/index
   contributing/index
   glossary
   appendix/sst_and_placement
