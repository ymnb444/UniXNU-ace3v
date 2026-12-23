# UniXNU-ace3v

一加 Ace 3V（PJF110，SM7675）的 UniXNU format-2 设备仓（**iPadOS 27 移植中 / 双系统保留原 ColorOS 与数据**）。

本仓由 `UniXNU-uke`（小米平板 7，同 SM7675 / Adreno 732）改编而来：
SoC 共享层 `UniXNU-sm7675-common`、GPU 配置、驱动组件选择沿用 uke；
板级实测值（CPU/内存/userdata LBA/GPU 固件哈希）见 [docs/HARDWARE.md](docs/HARDWARE.md)。

## 当前状态（2026-12-24）

目标：通过 UniXNU 在 Ace 3V 上启动 iPadOS 27.0.1（24A446，arm64e），最终保留原 ColorOS 和数据实现双系统。当前**仍只做 `fastboot boot` 测试，不写设备分区、不擦 `/userdata`**。

- [x] 阶段 0：`fastboot` / `fastboot boot` 实测可用、解锁与槽位确认
- [x] 阶段 1：设备输入采集 + 关键分区备份（`device-info/20261221-201054/`）
- [x] 阶段 2：设备仓库骨架（`board.toml` / `dts` / GPU 固件哈希已填 Ace 3V 值）
- [x] 阶段 3：`uefi-ace3v`（Mu-Silicium 平台包）+ M1 真机 UEFI 菜单
- [x] 阶段 4：XNU + payload + prelink 适配（M2–M25，`unresolved closure references: 0; stubbed functions: 0`）
- [ ] 阶段 5：root policy / APFS / UFS root / 用户态 / 显示 / 触控 / GPU / iOS 首开

### 最新进度

- **M25**（CI run `51441350808`，镜像 `boot_ace3v_m25.img`，SHA-256 `b11d30c7…606cb3`）：真机已经越过上一轮 `IOUSBMassStorageDriver` 的 PAC failure，进入自研 `SourceStorage`，停在 `SourceStorage.cpp:159` 的 root policy 校验失败。
- **根因定位**：M25 payload 中 `/chosen/memory-map/RootPolicies` 占位和 `/chosen` 身份/域均正确，`VROOTB01` 内两份 544 B 签名头 RSA 签名有效；但 `OwnerBootIdentity.h` 仍固定旧 header SHA-256，与恢复后的 24A446 策略头不一致。
- **M26 修复**：更新 `OwnerBootIdentity.h` 两个 signed-header SHA-256 pin；给 `SourceRootPolicies.cpp` 增加失败步骤码 `step/a/b`，`SourceStorage.cpp` 的 panic 直接打印具体失败分支（不再只显示笼统错误）。保留全部验签，不取消安全检查。
- **M26 构建**：CI run `51456205863` 成功，`missing: {}`、`stubbed: {}`；镜像 `m26/boot_ace3v_m26.img`，31,543,296 B，SHA-256 `dc7e019718e3df413578ccab0f63aa239b4a2d1cec3d83964803fbc77da8276a`；CDN 短链 `https://aka.doubaocdn.com/s/r0lDlx4GFu`。
- **M26 真机结果（2026-12-24）**：`fastboot boot` 成功通过 root policy 校验，并加载 APFS、注册 UFS/RAM、完成 SoftwareAES/Image4 依赖及 UFS GPT 解析；停在 `NativeUfs::startRoot()` 的 root step 3：`SourceStorage: UFS start failed (root step 3: root manifest rejected)`。原因是 `userdata` 首块仍是原 ColorOS 数据、没有 `SHNGROOT` 根镜像 manifest（`manifestStatus != 0`），不是内核 prelink/root policy 故障。
- **下一步**：为 iPadOS root 准备独立分区/存储，保留原 ColorOS 与数据；任何 GPT/F2FS 写操作都需要再次明确授权，当前仍未写分区、未擦 `/userdata`。

详细记录与构建证据见 [docs/PROGRESS.md](docs/PROGRESS.md)。

已知与 uke 的差异：触控为 Synaptics S3910（非 Novatek NT36532）；面板为 `AA553_P_7_A0001`（非 O82）；GPU 固件哈希不同（已更新）。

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
