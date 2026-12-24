# UniXNU-ace3v

一加 Ace 3V（PJF110，SM7675）的 UniXNU format-2 设备仓。
当前目标已切换为 **iPhone 16 Pro Max（iPhone17,2 / D94AP）的 iOS 26.5.2（23F84，arm64e）**，在 Ace 3V 上启动；保留原 ColorOS 数据的双系统方案尚未写分区。

本仓由 `UniXNU-uke`（小米平板 7，同 SM7675 / Adreno 732）改编而来：
SoC 共享层 `UniXNU-sm7675-common`、GPU 配置、驱动组件选择沿用 uke；
板级实测值（CPU/内存/userdata LBA/GPU 固件哈希）见 [docs/HARDWARE.md](docs/HARDWARE.md)。

## 当前状态（2026-12-24，iOS 26 路线）

- **M26（iPadOS 27 24A446 历史产物）**：真机通过 root policy、APFS、UFS GPT，停在 `SourceStorage: UFS start failed (root step 3: root manifest rejected)`；镜像 `m26/boot_ace3v_m26.img`，已保留作历史验证。
- **新目标 iPhone17,2 iOS 26.5.2 23F84**：
  - [x] iPhone 26.5.2 KernelCache / DeviceTree / StaticTrustCache / SystemTrustCache 拉取与校验（kernelcache SHA-256 `2276364d…d1eabf`，base `0xfffffff007004000`）
  - [x] `profiles/os/ios-26.5.2-23F84/profile.toml`：产品 iPhone17,2/D94AP；`early_security_init=0xfffffff008edda30`；roots 适配 iPhone cache
  - [x] OS / SystemOS AEA 解密与 APFS 卷 UUID/镜像 SHA 计算并写入 profile
  - [x] 新 owner 密钥生成并完成 OS/SystemOS signed root policies 全块校验；owner identity/header pins 同步到 `OwnerBootIdentity.h` 与 `board.toml`
  - [x] TrustCache 打包（88,428 B，`c3aa9378…`）并写入 `board.toml`
  - [x] 生成 SHNGROOT v2 `build/userdata-root-ios26/userdata-root.img`（14,793,310,208 B，含 OS/SystemOS 窗口及 OS.vroot/SystemOS.vroot）
  - [ ] iPhone 26 kernel prelink（按 23F84/iPhone base 复核 fixtures 和锚点，产出新 `payload.img`）
  - [ ] 真机 `fastboot boot` 验证 iOS 26 内核
  - [ ] 经用户明确授权后刷写 `userdata`（会覆盖原 Android 数据）

**当前未写任何设备分区、未擦 `/userdata`；原 ColorOS 数据保持原状。** 下一步是 iPhone 26 kernel prelink 与 CI 输入适配，详见 [docs/PROGRESS.md](docs/PROGRESS.md) 末尾 2026-12-24 iOS 26 章节。

## 原始 uke 说明（保留）

# UniXNU-uke

Xiaomi Pad 7 / POCO Pad X1 (`uke`, SM7675) 的 UniXNU format-2 设备仓。
当前目标为 **iPadOS 27.0.1 / 24A446 / arm64e**，配置 `uke_ipados27_defconfig`。

2026-11-03，用户确认当前GPU版本的启动、桌面/设置图标和小组件加载、设置中上划Dock时的界面重启问题均已解决。
基线 `2026-11-03-ipados27-gpu-coreimage-resources`，CRC **90B6BC701210D9DB**。
完整镜像SHA、修复过程与验收范围见 [GPU-IOS27](docs/GPU-IOS27.md)，结构化记录见 [porting.toml](porting.toml)。
精确性能、长时间并发与跨冷启动缓存测试尚未量测。

## 构建与源码

技术路线为 Metal → metal2vulkan → Turnip → Darwin KMD → Adreno，使用真实chip ID `0x43030b00 / gen7_11_0`。
保持上游每进程VM、CP页表切换、mode2双ring抢占、FIFO/优先级、内存复用、缓存和恢复。
SM7675共享操作由 [UniXNU-sm7675-common](https://github.com/Allenwdk/UniXNU-sm7675-common) 提供；板级OPP、带宽、固件和分区输入归本仓。

在配好的 [UniXNU](https://github.com/Allenwdk/UniXNU) 工作树中执行：

```sh
./unixnu defconfig uke_ipados27_defconfig -D ../UniXNU-uke
./unixnu fetch -D ../UniXNU-uke
./unixnu build kernel -D ../UniXNU-uke
./unixnu build payload -D ../UniXNU-uke
```

IPSW、原24A446信任输入、现有Data seed、owner身份及gen71100固件等私有构建输入由本地配置提供，不随源码上传。
feeds中提交远端可获取的固定版本；可选本地覆盖放入忽略的 `local.toml`，不作为新克隆的前提。
内核与用户态GPU更改后必须重建匹配的addon和owner trust。构建细节见 [GPU-IOS27](docs/GPU-IOS27.md)。

160MiB原FAT使用标准UEFI压缩运输，vendor_boot采用压缩文件；须配套支持解压的 [uefi-uke](https://github.com/Allenwdk/uefi-uke)。
保留原DTB、table和bootconfig，最终vendor_boot小于96MiB。

## 刷写与记录

boot/vendor_boot必须成对刷 `boot_a`、`vendor_boot_a`、`boot_b`、`vendor_boot_b`，再 `fastboot set_active a`。
recovery转bootloader使用 `adb reboot bootloader`；不擦Data。构建/刷写成功与真机功能验收分开记录。
现有CPU回退基线为 `2026-11-03-ipados27-ca-surface-track`；具体命令见release README。

- [项目进度](docs/PROGRESS.md)
- [iOS27 GPU实现与验收](docs/GPU-IOS27.md)
- [历史GPU硬件记录](docs/GPU-PORT.md)
- [编辑与验证约定](AGENTS.md)

旧iOS17和早期stage-6记录保留在Git历史与GPU-PORT/PROGRESS中，不能代替当前27线状态。
