# OnePlus Ace 3V (PJF110, SM7675) — 实测硬件输入（阶段 1）

采集时间：2026-12-21，来源：本机 adb + root（KernelSU）实测；原始文件见
Windows 项目目录 `device-info/20261221-201054/`。

## 设备身份
| 项 | 值 |
|---|---|
| 型号 / 设备代号 | PJF110 / OP5CFBL1（一加 Ace 3V） |
| SoC | SM7675（cliffs），`ro.board.platform=cliffs`，`ro.soc.model=SM7675` |
| 当前槽位 | `_b`（slot-count 2） |
| 解锁状态 | `unlocked: yes` / `Device unlocked: true` / `verifiedbootstate=orange` |
| 内存 | 12 GB（MemTotal 11,580,284 kB） |
| 存储 | UFS 4.0，`1d84000.ufshc`（与 uke 相同） |
| 屏幕 | 2772×1240，density 560，面板 `qcom,mdss_dsi_panel_AA553_P_7_A0001_dsc_cmd` |
| 触控 | Synaptics **S3910**（`syna_tcm` / `touchpanel`，input Phys `synaptics_tcm/touch_input`） |
| Wi-Fi/BT | 设备树 `qcom,wcn6750` |
| fastboot | `max-download-size=805306368`，`fastboot boot boot_b.img` **实测可用**（临时启动回到系统） |

## 内存窗口（ADT / 内核可用）
设备树 `memory/reg` 含多段，其中高地址两段：
- `0x8c0000000 + 0xc0000000`
- `0x980000000 + 0x180000000`

合并为一段连续：**base `0x8c0000000`，size `0x240000000`（9 GiB）**，与 uke 的
`dram_base`/`dram_size` 完全一致。

## CPU（与 uke 同拓扑）
| CPU | affinity | capacity-dmips-mhz | qcom,freq-domain | cluster-type |
|---|---|---|---|---|
| cpu0–2 | 0x0–0x200 | 0x400 | 0 → domain 0 | E |
| cpu3–6 | 0x300–0x600 | 0x69a | 1 → domain 1 | P |
| cpu7 | 0x700 | 0x733 | 2 → domain 2 | P |

timebase-frequency 19200000。DT compatible 为 `qcom,kryo`（uke 板 DTS 写的是
`arm,cortex-a720`，编译 ADT 时按 uke 写法保持即可）。

## GPU（Adreno 732，`0x43030b00` / gen7_11_0）
- `qcom,kgsl-3d0@3d00000` compatible：`qcom,adreno-gpu-gen7-11-0`, `qcom,kgsl-3d0`
- GPU 频率：950 / 900 / 835 / 736 / 684 / 633 / 500 / 353 / 255 MHz（9 档，最小档为当前）
- 地址：`gpu_base=0x3d00000`(0x40000)，`gmu_base=0x3d68000`(0x37000)，
  `gmu_pdc_base=0xb280000`(0x10000)，`smmu_base=0x3da0000`(0x40000)
  （gpucc `0x3d90000` / gcc `0x100000` 来自 SM7675 共享层）
- 本机 `/vendor/firmware` 中的 gen71100 固件（**与 uke 的 sqe/zap 不同，必须用本机哈希**）：

| 文件 | 字节 | sha256 |
|---|---|---|
| gen71100_gmu.bin | 80680 | 435c7bac9a328b8a100df930b84b65b4d579e42be44785d0e60e3729291bb864 |
| gen71100_sqe.fw | 67348 | eee95622aa1e487e96de55469a65c5642ce9b8c724f9da768c79fe54df760eff |
| gen71100_zap.mbn | 12088 | f93b73b97dfdf95834cacb9051d91b1fc4ec20343671eee7dfcde32707131037 |

## 分区（GPT，LBA=4096）
- LUN0 `sda`：persist / misc / keystore / frp / vbmeta_system_a/b / vbmeta_vendor_a/b /
  metadata / rawdump / splash_odm / **super (15 GiB)** / **userdata**
- `userdata`：first_lba `0x3d82ec`，last_lba `0x3a773fa`（218.49 GiB）
- `boot_b` 为 Android boot v4（header_version=4），192 MiB；`vendor_boot_b` 192 MiB；
  `init_boot_b` 8 MiB；`dtbo_b` 24 MiB；`recovery_b` 100 MiB。
- 本机已备份到 `device-info/20261221-201054/backup/`（含 SHA256SUMS.txt）。

## 其他
- `reserved-memory/splash_region`：`0xe3940000`，size `0x2b00000`（与 uke 相同；
  写 bootimg DTB 时保留）。
- 原厂 cmdline 面板参数：`msm_drm.dsi_display0=qcom,mdss_dsi_panel_AA553_P_7_A0001_dsc_cmd:PanelID-0x00810401:...`
  与 `oplus_bsp_tp_custom.dsi_display0=...:synaptics-s3910`。

## 待办（与 uke 不同的部分）
- [ ] UEFI 平台：新建 `uefi-ace3v`（Mu-Silicium，参考 uefi-uke 的 `Platforms/Xiaomi/ukePkg`），
      本仓 `board.toml` 的 `[firmware] config/dsc/fd` 目前仍是 uke 值（TODO 标注）。
- [ ] 触控：Synaptics S3910 驱动（uke 的 `ShengNovatekTouch` 不适用），需取 S3910 固件。
- [ ] 面板：AA553_P_7_A0001 的 DSI 时序与 DPU 配置（uke 的 O82 不能直接套）。
- [ ] 电源/充电/电池：双电芯 100W（SUPERVOOC S），uke 无对应驱动。
