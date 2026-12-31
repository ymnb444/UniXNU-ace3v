# 一加 Ace 3V 运行 iOS 26.5.2（23F84）用户态：IOMFB type 7（RelbufInfo）与静态 logo 卡点技术参考

> 整理时间：2027-01-01 02:40（GMT+8）  
> 最后实测镜像 tag：`alink7h2`（构建 job `015254-592`）  
> 状态：内核无 panic、无 PAC 崩溃，backboardd 与 SpringBoard 存活，但纯 CPU 软渲染只出了 4 帧后永久停在**静态开机 logo**。设备目前已由用户手动放回 TWRP recovery，并从 `sda14` 成功拉回完整内核日志。

---

## 1. 目标与硬性约束（后续接手必须遵守）

- **最终目标**：在一加 Ace 3V（型号 `PJF110`，序列号 `24e82a29`）上运行 iOS 26.5.2（23F84）用户态，采用纯 CPU 软渲染打通 SpringBoard / backboardd 持续出帧，离开开机 logo，进入锁屏/桌面。
- **构建硬约束**：`D:\unixnu-local\config.json` 中 `baseline_ok=false`。**严禁**提交含 `data-reset` 的构建参数。每次构建后必须确认 job 的 `del_args=[]`（`status.json` 中 `spec.del_args` 和 `spec.keep_data_reset=false`）。
- **启动硬约束**：平时调试**只用 `fastboot boot` 临时启动**，严禁 `fastboot flash` 写任何分区。手机若处于 TWRP recovery，先 `adb -s 24e82a29 reboot bootloader` 进入 fastboot 再 `fastboot boot <img>`。
- **收尾约束（全部成功后才执行）**：用原厂 recovery 恢复 recovery 分区。本地候选文件已核实**存在且字节完全相同**：
  - `C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\cos17\images\recovery.img`
  - `C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\recovery.img`
  - 大小均为 `104857600`（100 MiB），SHA-256 均为 `5b920a54d3425498f9c0fcfb2c143062725683fd6b86812cb0478248eaf1e1d2`。
  - 注意：尚未将上述文件与设备当前 recovery 分区 dump 做哈希比对；真正恢复前建议先在 TWRP 里核对。

---

## 2. 当前代码与产物索引

### 2.1 本仓库内相关文件

- `package/DisplayCallTrace27.cpp`（本次提交包含此前未提交的约 509 行新增代码，与 `alink7h2` 实跑源码一致）：
  - 在原有 `IOMobileFramebufferUserClient` 方法调用观察基础上，加入了：
    - `recordSwapAllocated` / `recordSwapSubmitted`：记录外部客户端 `sel=4` 分配到的 swapID 与 `sel=5` 提交时间。
    - 内核线程 `alRelbufWorker`（20ms 周期）：先 `flushPendingRelbuf()`，再周期性 `autoLinkStep()`。
    - `autoLinkStep()`：找 `kport[7] != 0` 的非 external UserClient（即 backboardd 连接），用 `scanForHandle()` 在 backboardd 地址空间扫真 `H`；找到后用 `callKernel4(alRegAddr, uc, typeCb7, foundHandle, 7)` 调内核 `register_slot210_impl`，再以 `relbufinfo_notify_old`（`0x47240`）按每个已提交 swapID 延迟 20ms 投递 type 7 通知。
    - `native_legacy_trace_stats()`：周期打印 `UKE TL`（`display + 0x17b8 + t*16` 的 TAILQ 头）、`UKE VT`、`UKE DISP` 采样、`UKE SEL`/`UKE SEL2` 选择子计数与最后返回值、`UKE NPORT`（`uc + 0x110 + t*0xb0` 的 `port`/`ref`/`linked`）。
- `tools/iomfb-re/`（本次新增的离线逆向与拉日志参考脚本）：
  - `kernel_static_analysis.py`：内核段映射、chained fixup 虚表解码、`bti c` thunk 跟随、`IOExternalMethodDispatch` 表 dump、反汇编。已实测通过。
  - `u_cache.py`：用户态 dyld 共享缓存读取与反汇编辅助（有已知局限，见 §9.2）。
  - `deploy_split67.py`、`watch_pull_h2.py`：TWRP 检测、`sda14` 尾部 32MiB `dd` 拉取、`decode-ukelog.py` 解码与自动 `reboot recovery` 监听脚本。
- `docs/attachments/iomfb-type7-20270101/ukelog-alink7h2-excerpt.txt`：从完整日志提取的关键行摘录（`UKE ALINK`、`UKE NPORT`、`UKE VT`、CPU 出帧、pid 62 的 `UKE SEL` 首尾样本、panic/PAC 计数等）。

### 2.2 本地（未上传 Git 的大文件）产物

| 文件 | 大小 | SHA-256 / 说明 |
| --- | --- | --- |
| `D:\unixnu-local\out\boot_local_015254-592_alink7h2.img` | 28,696,576 | `fd0868ca470b2c6ec234e7b1289914be72195c9d5750526429450d957f6ebbdf`（`del_args=[]`，未含 `data-reset`） |
| `D:\unixnu-build\logs\ukelog-alink7h2-20270101-020429-last.txt` | 1,905,480 | `82996bb45b02787990207ec21682a6f5826a1531160bac46d8798f1e02d6c4aa`（同目录另有 `-all.txt` 和 `.bin`） |
| `D:\unixnu-build\out\alink7fix-kernel.macho` | 88,129,536 | `04d3995e2fde7996033bff23a154ebbe8204d42a61248c63c8e3d7c6540afed4`（离线反汇编用内核副本） |
| `D:\unixnu-assets\ios26\userdata-root-ios26.img` | ~14.8 GB | 含 dyld 共享缓存与 APFS 文件（离线用户态反汇编数据源） |

内核兼容性说明：`alink7h2` 构建产物自身 `kernel_sha256` 为 `0823c8d754eec64623bb901538048b48ed742fb9b423c8666a9d58aaa086db02`，但 `DisplayCallTrace27.cpp` 运行时对 `kStaticRegSlot210`（`0xfffffff009d33d64`）和 `kStaticRelbufInfo`（`0xfffffff009d47240`）做了 `pacibsp` 指令字检查并通过（日志无 `bad kernel fn sig`），且 `UKE VT` 打印的 `vt=fffffff007d20810` 与离线解码一致，故本文列出的未滑动内核地址适用于 `alink7h2`。

---

## 3. `alink7h2` 实机现象与精确结论

### 3.1 现象与时间线

- **0 次 PAC 异常、0 次 panic**：日志中无 `pac_exception`、无 `type7_cb` 崩溃重启，内核没有 panic。
- 内核工作线程 `alRelbufWorker` 于 t≈33.20s 启动（`UKE ALINK worker started`）。
- `backboardd`（pid 62）与 `SpringBoard`（pid 28）在 t≈55s 后启动并**一直存活到 t≈1223s 日志结束**，期间没有崩溃循环。
  - **纠正旧误判**：日志里 `pid 485 = bluetoothd`、`pid 486 = aonsensed`；`pid 269`（旧 `bluetoothd`）、`pid 336`（`LocalStorageFileProvider`）等也不是 backboardd。`UKE SEL` 里非 62 的 IOMFB 调用来自其他守护进程的 IOMFB 连接。
  - `UKE VT` 的 `fb` 地址在 t≈1213s 前后由 `0xfffffff57deff000` 变为 `0xfffffff7826f0000`（display 对象切换/重建过一次，但进程没死）。pid 62 末次 `UKE SEL` 为：
    ```
    3:1/1/0 4:2/2/0 5:2/2/0 6:3/3/e00002d5 8:1/1/0 12:1/1/e00002c7 15:1/1/e00002bc
    18:1/1/0 22:1/1/e00002c7 25:1/1/0 27:1/1/e00002c7 29:1/1/0 33:1/1/e00002c7
    50:1/1/e00002c7 57:1/1/e00002c7 68:1/1/0 74:1/1/e00002c7 79:1/1/e00002c7
    82:2/2/0 84:1/1/e00002c7 88:1/1/0
    ```
    （早期样本曾记录到 `4:4/4/0 5:4/4/0`；末段行只统计了当前 client row。）
- **纯 CPU 软渲染只完成 4 帧**：
  ```
  [  88.270333]: UKE CPU frame done=1 ... len=13749120
  [  88.372555]: UKE CPU frame done=2 ...
  [  88.445141]: UKE CPU frame done=3 ...
  [  124.789021]: UKE CPU frame done=4 ...
  ```
  之后再无 `frame done`。用户看到的屏幕就是**静态 logo 不动**。
- backboardd 的 `UKE NPORT` 从 t=58.8s 起**只有 type 7 有通知 port**：
  ```
  UKE NPORT pid=62 type=7 port=fffffff44b04e3e0 ref=0 linked=0
  ```
  即 backboardd 调用了 `IOConnectSetNotificationPort(conn, 7, port, 0)`，把 type 7 slot 的 `S[0]`（内核 `kport`）写好了，但 `linked`（`S+0x7c`）始终为 0。
- `UKE TL` 从 t=33s 到 t=1223s **全程为空**（`display + 0x17b8 + t*16` 8 个 TAILQ 头全为 0）。

### 3.2 直接原因：我们的 `H` 扫描器根本没工作

日志反复出现（每 2s 一次，到 attempt 230+ 仍一样）：
```
UKE ALINK link7 unresolved attempt=N iomfb=23585d000 t5cb=1e760002358896d4 t7cb=ad6000023585eaec
UKE ALINK scan cands=0 execRanges=1 bestScore=0 bestCount=0 bestNsig=0 first=0 scanned=0MB
```
- `kTypeCbTableOffset = 0x5a54da20` 是对的：运行时 `tbl[7] = 0xad6000023585eaec`，剥离 PAC 后低 40 位 `0x23585eaec - iomfb(0x23585d000) = 0x1aec`，正好是 `table[7]` 的真实偏移 `IOMFB+0x1aec`（`tbl[5]` 偏移 `0x2c6d4` 也吻合）。
- 失败在 `scanForHandle()` 的 `vm_map_region_recurse_64` 遍历：代码用 `VM_REGION_SUBMAP_INFO_V2_COUNT_64` 并在 `info.is_submap` 时 `cursor += size; continue` 跳过子映射。结果返回的 `execRanges=1`、`scanned=0MB`，连一个可读写的普通区间都没扫到，自然找不到 `H`，`sel=72` 从未被调用，也从未发出过任何 type 7 通知。

### 3.3 核对：`register_slot210` 的 `flags`（x4）参数当前没有传错

- `register_slot210_impl` 原型为 `(x0=uc, x1=cb, x2=handle, w3=type, w4=flags)`。
- 现有 `callKernel4(fn, a0, a1, a2, a3)` 的内联汇编里已经包含 `mov x4, xzr`（会显式把 `x4` 清零），`autoLinkStep` 调用 `callKernel4(alRegAddr, uc, typeCb7, foundHandle, 7)` 时 `7` 落在 `x3`（即 `type=7`），`flags`（`x4`）实际为 0。
- **结论**：现有代码里 `flags` 本来就是 0，没问题（此前有“flags 传了 7”的说法是把 `x3=type` 与 `x4=flags` 混淆了，予以澄清）。当前挂链失败的真正原因是 `H` 没找到（§3.2）以及原生未注册（§3.4）。后续若更换调用包装函数，仍要确保 `x4=0`。

### 3.4 更深层原生原因：为什么 backboardd 自己从不调 `sel=72`（`link72`）？

这是本轮最重要的用户态逆向发现：

1. backboardd 调过的 selector 集合中**从来没有 72**（`sel=72` 即 `link72` 调的内核接口）。但 backboardd 确实给 type 7 调了 `IOConnectSetNotificationPort`（`S[0]` port 非零）。
2. 在 IOMFB 用户态二进制里，`H` 的方法表槽 `H+0xa28` 指向 **`link72`（`IOMFB+0x28218`）**，`H+0xa30` 指向 **`unlink`（`IOMFB+0x282a0`）**。
3. IOMFB 里专门对应 type 7 的导出 C API 是 **`IOMobileFramebufferRelbufInfo`（`IOMFB+0x27174`）**，反汇编逻辑如下：
   - 字符串证据（紧邻排列在 `IOMFB __TEXT` 字符串区）：
     - `IOMFB: IOMobileFramebufferRelbufInfo : fb passed is NULL`
     - `SupportRelbufInfoCb`
     - `IOMFB: IOMobileFramebufferRelbufInfo API is not supported`（返回 `0xe00002c7`）
     - `IOMFB: IOMobileFramebufferRelbufInfo API is disabled`
     - `IOMFB: IOMobileFramebufferRelbufInfo API is enabled`
   - 流程（伪代码）：
     ```c
     IOReturn IOMobileFramebufferRelbufInfo(H *fb, void (*cb)(...), void *ctx, int enable) {
         if (!fb) { log("...fb passed is NULL"); return 0xe00002c2; }
         // IOMFB+0x5948: 用 [fb+0x10] 的 IOService 端口做 IORegistryEntryCreateCFProperty，
         // 读取键名 "SupportRelbufInfoCb"（CFString 常量位于 __AUTH_CONST 0x2831aed00 处，已核实相邻字符串），
         // 并以 CFNumberGetValue(type=3) 取整型值；取不到或值为 0 返回 0。
         if (!check_registry_int_prop(fb->service /*H+0x10*/, "SupportRelbufInfoCb")) {
             log("IOMobileFramebufferRelbufInfo API is not supported"); // os_log level 3
             return 0xe00002c7; // 0xe00002c2 + 5
         }
         if (!cb || !enable) {
             // 走 H+0xa30 (unlink)，传 type=7
             return fb->method_a30(fb, 7, ...);
         }
         log("IOMobileFramebufferRelbufInfo API is enabled");
         return fb->link72(fb, 7, cb, ctx); // H+0xa28
     }
     ```
4. **关键证据**：在离线内核 `alink7fix-kernel.macho` 里搜索字符串 `SupportRelbufInfoCb` **结果为不存在**（`offset: None`）！也就是说当前加载的这套 IOMFB 内核驱动**从未给 display service 设置 `SupportRelbufInfoCb` IORegistry 属性**。
5. 推论：原生流程中 backboardd（或其调用的框架层）很可能调用过 `IOMobileFramebufferRelbufInfo(fb, cb, ctx, 1)`，但因为 `SupportRelbufInfoCb` 属性为 0/不存在而在第一道检查就返回 `0xe00002c7` 并打印 `"API is not supported"`（`os_log` 消息进了 logd，不会出现在内核 ring buffer 的 uke 日志里），从而：
   - `link72` 从未被调用；
   - `sel=72` 从未被调用；
   - `H+0x810` 与 `H+0x7d8` 从未被写入（IOMFB `__text` 里**唯一**写这两个偏移的地方就是 `link72` 的 `H[type*64+0x650]` 和 `H[type*64+0x618]`）；
   - type 7 的 `S+8` 节点从未挂进 `display+0x1828` TAILQ。

> 这一条解释了为什么“内核侧原生 TAILQ 全空、`linked=0`、backboardd 只设了 type 7 port、从不调 `sel=72`”——在原生设备上这个属性本应被 display 驱动置为真。

---

## 4. 内核关键地址、虚表与结构（chained fixup 解码）

### 4.1 内核地址基址与 chained fixup 格式

- 离线内核 `__TEXT` 未滑动基址（`BASE`）= **`0xfffffff007004000`**。
- 段信息：`__DATA_CONST` = `0xfffffff007c78000..0xfffffff008240000`（实际段表以 `kernel_static_analysis.py` 解析为准），`__TEXT_EXEC` = `0xfffffff00827c000` 起、文件偏移 `19365888`（`0x1278000`）。
- **`__DATA_CONST` 中的虚表项、`IOExternalMethodDispatch` 函数指针均为 chained fixup 编码**，形如 `0x8011a59b03fb3808`：
  - 函数真实静态 VA = **`BASE + (entry & 0xffffffff)`**。
  - bits 32..47 是 PAC 鉴别码（例如 `0xa59b` 正好对应调用点的 `movk x16, #0xa59b, lsl #48`）。
  - 高 16 位是链元数据（`0x8011`、`0x8020` 等）。
- 内核对象虚表指针本身用 `autda` 鉴别，salt 为 `0xcda1 << 48 | (obj_addr & 0xffffffffffff)`（见 `DisplayCallTrace27.cpp` 第 640–647 行，`native_legacy_object` 虚表 `vt=0xfffffff007d20810`）。

### 4.2 通知 slot `S` 布局（`S = uc + 0x110 + type * 0xb0`）

type 7 的 `S` 在 `uc + 0x5e0`（`0x110 + 7*0xb0 = 0x5e0`）：

| 相对 `S` 偏移 | 内容 | 说明 |
| --- | --- | --- |
| `S+0x00` | `kport`（`ipc_port_t*`） | 由 `setNotificationPort`（`0xfffffff009d330f8`）写入 |
| `S+0x08` | **TAILQ 节点头 `node`**（`next` 在 `S+0x08`，`prev` 在 `S+0x10`） | `register_slot210_impl` 传给 provider `+0x690` 的 `x2` 就是 `S+8` |
| `S+0x10`（`node+0x08` 处 `prev`） | TAILQ `prev` | 与内核 TAILQ 头/节点约定一致 |
| `S+0x10`/`node+0x10` 描述（按 sender 实际使用） | `asyncRef` 起始地址 = **`S+0x20`（即 `node+0x18`）** | `0x46bf0` 将 `uc` 写入 `node+0x10`；sender 遍历 TAILQ 时以 `entry + 0x18` 作为 `asyncRef*`（`entry` = `S+8`，`entry+0x18` = `S+0x20`） |
| `S+0x20`（`asyncRef[0]`） | `(kport & ~3) \| flags` | 低 2 位含标志；bit0=1 表示 64 位 payload 槽（每个 u64） |
| `S+0x28`（`asyncRef[1]`） | **`cb`**（`link72` 传入 `table[type]`） | 会被 `sender` 拷进 Mach 消息体，由 IOKit 用户态接收器以 `blraaz` 调用（必须 PAC IA ctx0 签名有效） |
| `S+0x30`（`asyncRef[2]`） | **`handle`**（`link72` 传入 `H`） | 作为 `cb` 的 `x0` 参数 |
| `S+0x38..0x70`（`asyncRef[3..7]`） | 其余 async ref 字段 | 一并拷入消息 |
| `S+0x7c`（`node+0x74`） | **`linked` 标志字节**（bit0） | `0x46bf0` 置 1；`linked=1` 表示已挂链 |
| `S+0x90` | `ref`（32 位，`IOConnectSetNotificationPort` 第 4 参） | backboardd type 7 为 0 |
| `S+0x98`、`S+0xa8` | type 3 专用字段 | `setNotificationPort` 里 type==3 有特殊分支 |

`display` 上的 TAILQ 数组：`head` 在 `display + 0x17b8 + type*16`，`tail` 在 `+8`（**type 7 的头就是 `display+0x1828`**）。订阅/动作管理器对象在 `[display+0x1858]`，其虚表 `+0xe8` 是 `runAction` 式分发器（鉴别码 `0xf9ff`，`x17 = obj | 0xcda1<<48`）。

### 4.3 关键内核函数（未滑动 VA）

| 地址 | 名称/作用 | 关键点 |
| --- | --- | --- |
| `0xfffffff00ac1632c` | `proc_selfpid` | 用于算内核 slide：`slide = xpaci(&proc_selfpid) - 0xfffffff00ac1632c` |
| `0xfffffff009d330f8` | `setNotificationPort(uc, port64, w2=type, w3=ref32)` | `pacibsp` 入口；`type<=7` 且 `S[0]==0` 时写 `S[0]=port`、`S[0x90]=ref`；**不碰 TAILQ、不置 linked**。在 `0xfffffff008130178` 有虚表/方法表引用（鉴别码 `0xbcef`） |
| `0xfffffff009d33d64` | **`register_slot210_impl`** | 精确签名：`(x0=uc, x1=cb, x2=handle, w3=type, w4=flags)`。`w3>7` 返回 `0xe00002c2`；**`x1(cb)==0` 走注销分支调 provider `+0x698`**；`cb!=0` 组栈上 4 元组 `{uc, S[0](kport), cb, handle}`（`sp`），以 `(provider, w1=type, x2=S+8, x3=sp)` 调 provider 虚表 `+0x690`（鉴别码 `0xa59b`）；若 `flags(w4)!=0 && ret==0` 再调 `+0x6a0`（鉴别码 `0x729c`） |
| `0xfffffff009d35b44` | external method **sel 72** | `scalarInCount=4`；`ldp x1, x2, [scalarInput]`（`x1=cb`、`x2=handle`），`w3=scalarInput[2]`（type），`w4=scalarInput[3]`（flags），尾跳 `0x33d64` |
| `0xfffffff009d35b5c` | external method **sel 73** | `scalarInCount=2`；`w1=scalarInput[0]`（type），`w3=scalarInput[1]`（flags），`x2=S+8` 调 provider `+0x6a0` |
| `0xfffffff009d35bd8` | external method **sel 74** | 调 provider `+0x6b8`；当前 provider 的 `+0x6b8` 是通用未实现桩 `0xfffffff00afa72cc`（返回 `0xe00002c2 + 5 = 0xe00002c7`）。**backboardd 调 `sel 74` 得 `0xe00002c7` 属预期，不是卡点** |
| `0xfffffff009d351fc` | external method **sel 68** | `scalarInput[0]` 作 type、`structureInputSize>>3` 作长度，调 provider `+0x740`（`0xfffffff009d4b730`） |
| `0xfffffff009d47240` | `relbufinfo_notify_old`（type 7 的 5 元组发送器） | `pacibsp` 入口；组 5 个 u64 `(zext32(swapID), ts_lo, ts_hi, dur_lo, dur_hi)`，遍历 **`display+0x1828`** TAILQ，对每个节点 `entry` 调 `sender(entry+0x18, w1=0, payload, w3=5, w4=1)`（`bl 0xfffffff009d3323c`）。返回 0 表示链表空/发送成功，失败返回 `0xe00002eb`。**全内核没有任何代码或 chained-fixup 数据引用它**（无静态调用者，属于遗留死代码但逻辑完整且与 type 7 回调格式精确匹配） |
| `0xfffffff009d3323c` | `sender` 的 `bti c; b` thunk | 跳到 `0xfffffff00aec6128` → `sender`（`0xfffffff00aec6130`） |
| `0xfffffff009d33244` | `setAsyncReference64` 的 `bti c; b` thunk | 跳到 `0xfffffff00aec3e78` |

### 4.4 Provider（display）虚表 `0xfffffff007d20810` 关键槽位

由 `UKE VT fb=... vt=fffffff007d20810` 确认：

| 虚表偏移 | entry 原始值（示例） | thunk | 真实实现（跟 `b` 后） | 行为 |
| --- | --- | --- | --- | --- |
| `+0x690` | 含鉴别码 `0xa59b` | `0xfffffff00afb7808` | `0xfffffff009d46b9c` | 订阅注册：通过 `[provider+0x1858]` 管理器对象虚表 `+0xe8` 执行回调 `0xfffffff009d46bf0`（`pacia` 上下文 `0xbd41`） |
| `+0x698` | 鉴别码 `0x2a83` | `0xfffffff00afb7810` | `0xfffffff009d46dac` | 注销订阅 |
| `+0x6a0` | 鉴别码 `0x729c` | `0xfffffff00afb7818` | `0xfffffff009d45840` | flags 联动（非零 flags 时走这里） |
| `+0x6a8` | — | — | `0xfffffff00afa72ac` | **未实现/断言桩**：调 `0xb014924`（`w0=0xd5`）后落入返回 `0xe00002c2` 的桩。所以注册时 **`flags` 必须为 0** |
| `+0x6b8` | — | — | `0xfffffff00afa72cc` | 通用未实现桩，返回 `0xe00002c7`（`sel 74` 用） |
| `+0x740` | 鉴别码 `0x4ee4` | `0xfffffff00afb78a0` | `0xfffffff009d4b730` | `sel 68` 用 |

`+0x690` 内部真正的挂链回调 **`0xfffffff009d46bf0`**：
- 要求 `type <= 7` 且 `node`（`S+8`）的 `node+0x74`（`S+0x7c` `linked`）为 0。
- 对 `type != 3` 调 `setAsyncReference64`（经 thunk `0x33244` → `0xfffffff00aec3e78`）填充 `node+0x18`（`S+0x20`）：`asyncRef[0] = (old & 3) | kport`（满足辅助条件再 `|1`），`asyncRef[1] = cb`，`asyncRef[2] = handle`。
- 把 `uc` 写入 `node+0x10`，把 `node`（`S+8`）插入 `display + 0x17b8 + type*16` TAILQ，置 `node+0x74 = 1`。
- **type 7 不触发 type 3/4/5 那些 `+0x9d8/+0x9d0/+0xa28/+0x958` 硬件虚表调用，直接返回 0**（纯软件操作，安全）。

### 4.5 `IOExternalMethodDispatch` 表

- 表基址 = **`0xfffffff0081302f0`**，记录步长 = **`0x18`（24 字节）**：`+0x00` chained-fixup 函数指针，`+0x08` u64 `q1`（低 32 位含 scalarInCount，`q1 >> 32` 含 structInSize 等），`+0x10` u64 `q2`（输出参数计数等）。表有效项大致到 `sel ~92/93`（`sel 94` 起 `q1` 已变成 chained-fixup 指针，说明越界进入下一张表）。
- 已确认部分项（完整可用 `python tools/iomfb-re/kernel_static_analysis.py dispatch` 导出）：
  - `sel 3` → `0x9d34944`（`q1=0x100000002`），`sel 4` → `0x9d34a98`（分配 swap 返回 swapID，`scalarOutCount=1`），`sel 5` → `0x9d34ad8`（提交 swap，`structInSize=0x588=1416`），`sel 6` → `0x9d34b5c`，`sel 7` → `0x9d34d24`，`sel 8` → `0x9d34d7c`。
  - `sel 68` → `0x9d351fc`；`sel 72` → `0x9d35b44`；`sel 73` → `0x9d35b5c`；`sel 74` → `0x9d35bd8`。

### 4.6 `sender`（`0xfffffff00aec6130`）与 IOKit 用户态接收器的精确对应（已逐字节闭环验证）

`sender(asyncRef=x0, w1=x9, payload=x2, w3=slot_count, w4=flags)`：
1. 先查 `asyncRef[0] & ~3 != 0`（即 `S[0]` kport 非空），否则直接返回 0 不发包。`w3 <= 0x10`。
2. 当 `asyncRef[0]` bit0 == 1（64 位模式）：
   - 内部缓冲区 `sp+0x10` 起始：
     - `sp+0x10`（w）= `0x13`
     - `sp+0x14`（w）= `8*w3 + 0x70`（大小）
     - `sp+0x18`（q）= `asyncRef[0] & ~3`（目标 port）
     - `sp+0x2c`（w）= `0x35`（外层消息 id，IOKit 入口检查 `[x1+0x14] == 0x35`）
     - `sp+0x30`（w）= `4 | (w3 << 3)`
     - `sp+0x34`（w）= **`0x96`**（内层消息 tag）
     - `sp+0x40 .. sp+0x70` = 拷贝 `asyncRef[1..7]`
     - `sp+0x78`（w）= `w9`（`sender` 的 `w1` 参数，`relbufinfo_notify_old` 传 0）
     - `sp+0x7c` = `memcpy` 拷贝 `w3` 个 u64 的 payload
   - 当 `w4` bit0=1 时走内核 mach 消息发送（`0xa691cb8`）。内核会把内部头转换为用户态 24 字节标准 `mach_msg_header_t`。
3. IOKit.framework 用户态接收函数 **`IOKit+0x28e0` 起（unslid VA `0x197e53800`，`msgh_id` 检查在 `0x197e53800`–`0x197e53804`，tag `0x96` 比较在 `0x197e538e0`）**：
   - 收到消息后 `x24 = user_msg + 0x18`（body 起点，对应内核 `sp+0x30`）。
   - `w9 = *(u32*)(x24+4) & 0xfff`（对应 `sp+0x34` 的 `0x96`）等于 `0x96` 时：
     - 计算 `w3 = (payload_bytes - 4) >> 3`（代入内核大小即等于传入的 `w3`，type 7 为 **5**）。
     - 当 `w3` 不是 0/1/2 时，走通用分支：
       - `x8 = [x24 + 0x10]`（即内核 `sp+0x40` = **`asyncRef[1]`**）作为函数指针 `cb`
       - `x0 = [x24 + 0x18]`（即 **`asyncRef[2]` = `handle` / `H`**）
       - `w1 = *(u32*)(x24 + 0x48)`（即 **`sender` 的 `w1` 参数 = 0**）
       - `x2 = x24 + 0x4c`（即 **payload 数组首地址 `&payload[0]`**）
       - 执行 **`blraaz x8`**：`cb(x0=H, w1=0, x2=payload_ptr, w3=5)`。
   - **PAC 要求**：`cb` 由 `blraaz` 调用，因此 `asyncRef[1]` 必须是用户态 IA key、零上下文（`paciza`）签名的合法函数指针。直接读 backboardd 地址空间 `iomfb_rt + 0x5a54da58` 处的 `tbl[7]` 原值即可拿到现成的合法 PAC 指针，**无需内核自行伪造用户态 PAC 签名**。

---

## 5. 用户态 IOMFB 关键结构与函数（unslid VA）

### 5.1 IOMFB 地址布局与 `table[]`

- `IOMFB_BASE`（`__TEXT` vmaddr）= **`0x228c61000`**，段大小 `0x39600`；`__text` 指令区从 **`IOMFB+0x9e0`（`0x228c619e0`）** 开始（段首有全零填充，capstone 必须设 `skipdata=True`），长度约 `0x38c20`。
- 其他已知段/数据地址（未滑动 VA）：
  - `__AUTH_CONST` = `0x2831ae548`（大小 `0xf58`）
  - `__DATA` = `0x27c974f50`
  - `__DATA_DIRTY` = `0x2800be7d0`
  - `__LINKEDIT` vmaddr = `0x28a0fc000`（`fileoff` 相对 LINKEDIT 子缓存头为 `0x4000`）
  - IOMFB 所在 `__TEXT` 子缓存：磁盘基址 `0x2ecf33000`（此处是子缓存 `dyld_v1` 头的**磁盘文件偏移**），其 `maps` 为 `[(va=0x225b14000, size=0x6e1c000, fo=0)]`，故 `VA v` 的磁盘偏移 = `0x2ecf33000 + (v - 0x225b14000)`（例如 IOMFB macho 头在磁盘 `0x2f0080000`，已验证 `cffaedfe`）。
- **`table[type]`（`cb` 表）位于 `0x2831aea20`**，即 `IOMFB + 0x5a54da20`（距 `__AUTH_CONST` 起点 `+0x4d8`），每项 8 字节，存的是 **PAC 签名的 chained-fixup 指针**（形如 `0x80200000a8c62aec`，低 32 位 = `target_va - 0x180000000`）：
  - `[0]` → `IOMFB+0x2c3bc`（`0x228c8d3bc`）
  - `[1]` → `IOMFB+0x5d4c`（`0x228c66d4c`）
  - `[2]` → 0
  - `[3]` → `IOMFB+0x2c434`（`0x228c8d434`）
  - `[4]` → `IOMFB+0x2c668`（`0x228c8d668`）
  - `[5]` → `IOMFB+0x2c6d4`（`0x228c8d6d4`）
  - `[6]` → `IOMFB+0x2c790`（`0x228c8d790`）
  - **`[7]` → `IOMFB+0x1aec`（`0x228c62aec`）**，type 7 槽地址为 `0x2831aea58`（运行时 `iomfb_rt + 0x5a54da58`）。

### 5.2 `H`（IOMFB 用户态句柄/对象）完整布局与来源

`H` 是一个 **堆分配的 `0xf30` 字节对象**，不是固定全局地址，由 `IOMFB+0x49e0` 写入调用者给的 `*out_H_ptr`：

- 分配与初始化：
  - `IOMFB+0x55e4`：`dispatch_once`（once block `IOMFB+0x586c`）初始化全局锁/zone 句柄 `[0x2800bf4c0]`，调 stub `0x22c995d20` 分配 `0xf30` 字节得到 `H`，初始化 `[H+0x14]=0`（IOKit conn）、`[H+0xc08]=1`、清零各槽位。
  - `IOMFB+0x49e0(w0, x1, x2, x3=out_H_ptr)`：分配后执行 `str x0, [x19]`（`*out_H_ptr = H`），`str w22, [H+0x10]`（`H+0x10` 存 arg0/service 参数），调 stub `0x22c995c70` 打开 IOKit 连接并把 `conn`（32 位 mach port name）写进 **`H+0x14`**。失败则 `free(H)` 并把 `*out_H_ptr` 清零。
  - 外层包装 **`IOMFB+0x5530(x0=cfg, x1=H** out_H_ptr)`**：以 `w0=[cfg+0x14]`、`w1=*(u32*)*(0x277bfd200)`、`w2=0`、`x3=out_H_ptr` 调 `IOMFB+0x49e0`。
  - 全局创建/获取包装函数 **`IOMFB+0x2a5a4(x0, x1=out_H_ptr)`**：
    - 遍历全局槽位表 **`0x2800beac0`**（16 项，步长 `0xa0`）：每项 `[slot+0]` 为名字/字符串指针，`[slot+8]` 为标志。
    - 找到匹配槽位 `x21` 后，若 `[slot+8] == 2` 且全局 `[0x2800be958]` 非零则直接分配并手工填 `H`（填 `H+0xbf0/0xbf8/0xc00` 等和一批 `paciza` 函数指针）；否则在 `IOMFB+0x2aa60` 处 `bl IOMFB+0x5530`（`x0=x21, x1=x20=out_H_ptr`）。
    - 成功后 `[H+0x888] = [slot+8]`，`[x20] = H`（`str x22, [x20]` 在 `+0x2aa50`），随后调 `IOConnectCallScalarMethod(conn, sel=0x58=88, ...)`（`0x22c995ad0`）。**backboardd 确实调了 `sel 88`（末次 `88:1/1/0`），证明 backboardd 的 `H` 是由这条路径创建的**。
- **H 的重要字段偏移汇总**：

| 偏移 | 含义 |
| --- | --- |
| `H+0x10` | `IOMobileFramebufferRelbufInfo` 里传给 `IORegistryEntryCreateCFProperty` 查 `SupportRelbufInfoCb` 的 service 端口/参数（低 32 位 `w0`） |
| `H+0x14` | 打开 IOKit 连接后的 `conn`（mach port name，`link72`/`IOMFB+0x27174` 用 `ldr w0, [H,#0x14]` 调 `IOConnectCallScalarMethod`） |
| `H+0x18` | 一把锁（`+0x18` 加减锁调用） |
| `H + 0x618 + type*64` | `type` 的 **`ctx`**（type 7 = **`H+0x7d8`**），`link72` 写入 |
| `H + 0x620 + type*64` | `type` 的信号量/计数对象（`table[0]` 等会读） |
| `H + 0x650 + type*64` | `type` 的 **`cb`**（type 7 = **`H+0x810`**），`link72` 写入，`paciza`（IA key, ctx 0）签名指针 |
| `H+0x810` / `H+0x7d8` | type 7 回调与 ctx（被 `table[7]` 读取，由 `link72(H,7,cb,ctx)` 写入） |
| `H+0x828` / `H+0x838` | 状态/标志字段（`+0x838` 可存 9 等） |
| `H+0x888` | 全局槽位的 `[slot+8]` 值 |
| `H+0x8d8` | 创建后可选回调（`IOMFB+0x5530` 里检查） |
| `H+0x8e0..0x968` 及 `H+0x9c0..0xbb8` | 初始化时写入的一批 **`paciza` 方法/函数指针**（接口表构建代码在 `IOMFB+0x4d80..0x5180` 附近，把一批 `paciza` 函数指针写到 `x0`（即 `H`）的这些偏移） |
| **`H+0xa28`** | **`link72` 方法指针**（`paciza` 签名，运行时剥离 PAC 后 = `iomfb_rt + 0x28218`）——**可用作在内存中定位真 `H` 的强指纹** |
| `H+0xa30` | **`unlink` 方法指针**（type 5 包装器 `IOMFB+0x25888`、type 7 unlink 分支 `IOMFB+0x27250` 均加载 `H+0xa30`） |
| `H+0xba8`、`H+0xbb0` | type 3 相关辅助方法指针 |

> **定位真 `H` 的可靠指纹建议**：在 backboardd 可读写内存中扫候选地址 `p`（8 字节对齐），检查 `strip_pac(*(u64*)(p+0xa28)) == iomfb_rt + 0x28218` 且 `strip_pac(*(u64*)(p+0x8e0)) - iomfb_rt == 0x1148`（`0x228c62148 - 0x228c61000 = 0x1148`）、`strip_pac(*(u64*)(p+0x8e8)) - iomfb_rt == 0x2778c`（`0x228c8878c - 0x228c61000 = 0x2778c`），再核对 `[H+0x14]` 与 backboardd 的 `conn` 一致。相比旧的“至少 4 个签名回调”弱条件既快又零误报。
>
> **不要用已失效的 `vm_map_region_recurse_64` 参数组合**：改为遍历内核 `vm_map` 的 entry 链表/rbtree（直接内核内存读 `map->hdr` 和 `vm_map_entry`），或用非递归 `vm_map_region`/`mach_vm_region` 逐 region 步进（对 `is_submap` 正确递归深度或显式按返回区间推进，不要跳过整块 `is_submap`）。注意用户态 VA 范围上限 `0x10000000000` 过滤（`scanForHandle` 第 308 行）在大地址布局下也可能误过滤堆区，建议放宽并先打印前 20 个 region 的 `base/size/prot/is_submap` 做诊断。

### 5.3 `link72`（`IOMFB+0x28218`）与 `unlink`（`IOMFB+0x282a0`）

`link72(H=x0, type=w1, user_cb=x2, user_ctx=x3)` 精确反汇编语义：
```c
kern_return_t link72(H *H, uint32_t type, uint64_t user_cb, uint64_t user_ctx) {
    uint64_t scalars[4];
    scalars[0] = table[type];        // 读自 *(0x2831aea20 + type*8)：PAC 签名的 table[type]
    scalars[1] = (uint64_t)H;        // handle = H
    scalars[2] = type;
    scalars[3] = 0;                  // flags = 0
    H->cb[type]   = user_cb;         // *(u64*)((char*)H + type*64 + 0x650) = user_cb  （type 7: H+0x810）
    H->ctx[type]  = user_ctx;        // *(u64*)((char*)H + type*64 + 0x618) = user_ctx  （type 7: H+0x7d8）
    return IOConnectCallScalarMethod(*(uint32_t*)((char*)H + 0x14), /*selector=*/0x48 /*72*/,
                                     scalars, 4, NULL, NULL); // stub 0x22c995ad0
}
```
`unlink(H, type)`（`IOMFB+0x282a0`）：组 `uint64_t scalars[4] = {0, 0, type, 0}`（`stp x8(type)` 写到 `sp+0x10` 即 `scalars[1]`，具体为 `scalars[0]=0`、`scalars[1]=type` 需按原指令核对——原指令为 `str x8(type), [sp, #0x10]`、`stp q0,q0` 清零 32 字节后 `str x8, [sp,#0x10]`，即 `scalarInput[0]=0, scalarInput[1]=type`；内核 `sel 72` 取 `cb=x1=scalarInput[0]=0` 触发 `register_slot210_impl` 的 `cbz x1` 注销分支，调 provider `+0x698`）。这正好印证了 `cb==0` 表示注销的设计！

### 5.4 `table[7]`（`IOMFB+0x1aec`）—— 内核 `sender` 消息在用户态的最终落点

IOKit 用户态接收器收到 `sender` 消息后调用 `asyncRef[1](asyncRef[2], 0, payload, 5)`，其中 `asyncRef[1] = table[7]`、`asyncRef[2] = H`。`table[7]`（`IOMFB+0x1aec`）逻辑：

```c
void table7_callback(H *H /*x0*/, uint64_t w1_unused /*x1*/, const uint64_t *p /*x2, payload*/, uint32_t n /*w3*/) {
    if (!H || n != 5) return;                       // cbz x0; cmp w3, #5
    uint64_t swapID = p[0];                         // x20 = ldp [x2] 的第一个 qword
    uint64_t ts     = p[1] | (p[2] << 32);          // x21（x8=p[1]，x9=p[2]，orr 在 ldr p[4] 之前）
    uint64_t dur    = p[3] | (p[4] << 32);          // x22（x10=p[3]，x8=p[4]）
    IOLog_or_oslog_event(0x31800078, H, (uint32_t)swapID, ts, dur); // bl 0x22c995ed0, w0=0x31800078
    void (*fn)(H*, uint64_t swapID, uint64_t ts, uint64_t dur, void *ctx) = H->cb_0x810; // [H+0x810]
    if (fn) {
        fn(H, swapID, ts, dur, H->ctx_0x7d8);        // x0=H, x1=swapID, x2=ts, x3=dur, x4=[H+0x7d8]; braaz x5
    }
}
```
**注意 `braaz x5`**：`H+0x810` 也必须是 **用户态 `paciza`（IA key，ctx 0）签名**的函数指针，否则会在 backboardd 里触发 PAC 认证失败（地址毒化后指令取指异常，backboardd 崩溃）。

---

## 6. 内核各通知类型（type 0..7）的发送器与链表对照

`display + 0x17b8 + type*16` 的 TAILQ 挂载节点格式一致（`entry = S+8`，`asyncRef` 在 `entry+0x18` = `S+0x20`），遍历循环都是 `x_next = [entry]`，通过 thunk `0xfffffff009d3323c` 调 `sender`：

| type | TAILQ head 偏移 | 找到的 sender 函数 | payload u64 个数 | 活跃状态 / 备注 |
| --- | --- | --- | --- | --- |
| 1 | `display+0x17c8` | `0xfffffff009d475d8`（发 2 个 u64） | 2 | 函数含 vtable `+0x7a8` 调用；活跃性未逐一追全 |
| 4 | `display+0x17f8` | `0xfffffff009d474e0`（发 3 个 u64：低32/高32/第三参） | 3 | **有静态引用**：`__DATA_CONST 0xfffffff0081344d8` 指针项、`0x9d...` 及 thunk `0xfffffff00afb782c`/`0xafb7d24` |
| 5 | `display+0x1808` | `0xfffffff009d4713c`（发 6 个 u64） | 6 | **活跃**：代码引用点 `0xfffffff009d3fd88`、`0xfffffff009d402a0`、`0xfffffff00afb7d24`（参数 `(display, a1, a2, a3)` 三个 u64 拆成 6 个 u32/u64 槽） |
| 7 | `display+0x1828` | `0xfffffff009d47240`（`relbufinfo_notify_old`） | **5**（`swapID, ts_lo, ts_hi, dur_lo, dur_hi`） | **无静态引用（遗留实现但格式与 `table[7]` 完全吻合）**。当前 `DisplayCallTrace27.cpp` 的 `flushPendingRelbuf()` 就是调用它，每个 `swapID` 延迟 20ms 发一次、成功置 `state=2` 不重复发（避免 drawable 二次释放） |

其他内核 `sender`（thunk `0x3323c`）调用点还有 `0xfffffff009d101f4`（TAILQ 在对象 `+0x1f0`，5 个 u64）、`0xfffffff009d11288`（`+0x1d0`，6 个 u64）、`0xfffffff009d11624`（`+0x1c0`，3 个 u64）、`0xfffffff009d11724`（`+0x190`，2 个 u64）、`0xfffffff009d117c4`（`+0x1e0`，0 个 u64）以及通用发送器 `0xfffffff009d4c808`（对传入链表头发 2 个 u64）等，但它们操作的是带 `+0xa0` 锁、TAILQ 偏移在 `+0x180..0x1f0` 的另一类管理对象，不是 `display` 的 `0x17b8` TAILQ。

---

## 7. 现在距离“离开静态 logo 到锁屏/桌面”还差什么？

综合以上证据，要让 backboardd 回收 drawable 并持续提交帧，必须同时满足以下四个条件（目前 1 个已满足，3 个未满足）：

1. **type 7 通知 Mach port 已就绪**：已满足（`uc+0x5e0` 的 `S[0]` = backboardd 设置的有效 port）。
2. **type 7 节点挂进 `display+0x1828` TAILQ 且 `asyncRef` 正确填充**：
   - 调内核 `register_slot210_impl(uc, cb=typeCb7, handle=H, type=7, flags=0)`（或直接调 `sel 72` 的用户态 `link72`），其中 `typeCb7` 从 backboardd 的 `iomfb_rt + 0x5a54da58` 读取（PAC 有效），`flags` 必须为 0。
   - 当前卡在 **找不到 `H`**（`vm_map_region_recurse_64` 扫描失效）。修好内存遍历 + 用 `H+0xa28` 强指纹即可解决。
3. **`H[0x810]`（用户回调）和 `H[0x7d8]`（ctx）必须有效且 PAC 匹配**：
   - 若只完成 (1)(2)，`table[7]` 收到消息后会在 `cbz x5` 处因 `H[0x810]==0` 直接返回，**不会调 backboardd 的任何释放函数**。
   - 方案 A（**最贴近原生，推荐优先验证**）：给 display IORegistry service 补上 `SupportRelbufInfoCb = 1` 属性（在 `DisplayCallTrace27.cpp` 或虚拟 display 驱动初始化时用 `IORegistryEntry::setProperty("SupportRelbufInfoCb", ...)` 设置），让原生 `IOMobileFramebufferRelbufInfo` 检查通过；然后让 backboardd 重新触发它的注册（或重启一次 backboardd/重新走初始化路径），backboardd 自己就会以正确的 `paciza` `cb` 和 `ctx` 调 `link72` → `sel 72` 完成全部挂链，我们再按需补发 type 7 通知即可。
   - 方案 B（内核侧直接补齐）：找到 backboardd 原本调用 `IOMobileFramebufferRelbufInfo`（`IOMFB+0x27174`）的调用点，取出它原本传入的 `cb`（`x1`，在调用方已用 `paciza` 签名）与 `ctx`（`x2`），在找到 `H` 后把这两个值写入 `H+0x810` / `H+0x7d8`，再执行 `register_slot210(..., flags=0)`。注意：由于之前分析时还没定位到 `backboardd` 可执行文件在本地 img 里的 Mach-O 头（`/usr/libexec/backboardd` 字符串在本地 img 里只出现在两个二进制 plist 中），这一步可以在真机 backboardd 内存里做，或在 `backboardd` 进程里对 `IOMobileFramebufferRelbufInfo` 入口下内核断点/探针抓 `x1/x2` 参数（最稳）。也可在真机 backboardd 的 `vm_map` 可执行段里搜调用 `IOMFB+0x27174` 的 stub 引用。
   - 方案 C（检查是否根本不是缺 type 7 释放）：把 backboardd 卡住时的线程状态（mach_msg 阻塞端口、semaphore 等待、continuation）与 4 个已提交 swap 的关系打印出来（仓库里已有 `package/ProbeThreadWaits.c`、`LegacyDisplayProbe.cpp` 的线程等待/栈回溯工具可直接复用），确认 backboardd 是在等 type 7 relbuf、type 1 vsync 还是别的条件（如 `sel 6` 返回 `0xe00002d5` 或某个被占用的 drawable 计数）。
4. **按真实提交的 swapID 及时发送通知且不重复释放**：`flushPendingRelbuf()` 当前以 `sel=4` 分配 + `sel=5` 提交记录来驱动（`recordSwapAllocated`/`recordSwapSubmitted`），投递 `relbufinfo_notify_old` 传 `(display, sid, now_abs, dur)`。若 backboardd 的 `cb` 是按 swapID 释放对应 drawable，必须确保传入的 `sid` 与 `sel 4` 返回的 swapID 一致、且每个 swap 只发一次。挂链生效后观察指标：
   - `UKE TL` 中出现 `t7=<非零>`，`UKE NPORT pid=62 type=7 ... linked=1`；
   - 日志出现 `UKE ALINK relbuf ok n=... sid=...`（且无 backboardd 崩溃/PAC 异常）；
   - `UKE SEL pid=62` 中 `4:`/`5:` 计数持续增长，`UKE CPU frame done` 从 4 持续增长 → 屏幕离开静态 logo 进入锁屏/桌面。

---

## 8. 复现构建、临时启动与拉日志步骤

### 8.1 本地增量构建（约 75–90 秒）

- 构建守护进程：`D:\unixnu-local\daemon.py`（监听 `D:\unixnu-local\queue`）。
- 提交命令（与 `alink7h2` 相同参数形态）：
  ```bash
  python /d/unixnu-local/submit_job.py --mode probe --tag <新tag> --no-boot --wait 260
  ```
- 检查 `D:\unixnu-local\jobs\<id>\status.json`：
  - 必须 `ok: true`，`spec.del_args == []`，`spec.keep_data_reset == false`，`spec.tag == <新tag>`。
  - `alink7h2` 对应的 job 为 `015254-592`，`boot_img = D:\unixnu-local\out\boot_local_015254-592_alink7h2.img`。

### 8.2 临时启动（严禁 flash）

- 当前手机处于 TWRP recovery（`adb devices` 显示 `24e82a29 recovery`）：
  ```bash
  <adb> -s 24e82a29 reboot bootloader
  # 等 fastboot devices 出现 24e82a29 后：
  <fastboot> -s 24e82a29 boot D:/unixnu-local/out/boot_local_<...>_<tag>.img
  ```
- `<adb>` / `<fastboot>` 路径见 `deploy_split67.py`：`C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\platform-tools\` 下的 `adb.exe` / `fastboot.exe`。
- 启动后需要让内核日志落盘/导出开关按之前流程工作（`DisplayCallTrace27.cpp` 的详细 selector 打印受 boot-arg `uke-display-trace=1` 控制；`UKE ALINK` / `UKE NPORT` / `UKE SEL` 汇总行不受该开关限制，`native_legacy_trace_stats` 周期输出）。

### 8.3 进 TWRP 自动拉日志

- 后台运行（参考 `watch_pull_h2.py`，改其中的 `tag` 字符串即可）：
  ```bash
  python D:/unixnu-build/watch_pull_h2.py
  ```
- 原理：监听 adb 进入 TWRP（`ro.twrp.version` 非空）或 fastboot 自动 `reboot recovery`；在 TWRP 里读 `/sys/block/sda/sda14/size`，`dd if=/dev/block/sda14 bs=4096 skip=<sectors//8 - 8192> count=8192`（取 userdata 尾部 32MiB 的 uke 日志区）经 `adb exec-out` 拉到本地 `.bin`，再用 `UniXNU-ace3v/tools/decode-ukelog.py`（加 `--all` 另存 `-all.txt`）解码成文本。

---

## 9. 工具使用注意事项与已知坑

### 9.1 内核反汇编坑（已踩过）

- capstone 必须 `md.skipdata = True`，否则遇到全零段填充就停止（`nins=0`）。
- 不同 capstone 版本对 `bl`/`b` 的 `op_str` 是否带 `#` 不一致，统一 `int(ins.op_str.lstrip("#"), 16)` 解析。
- thunk 常以 `bti c` 开头（`0xd503245f`），第一跳不是 `b`，跟随 thunk 时要跳过 `bti c`/`nop` 再跟 `b`（已在 `kernel_static_analysis.py` 的 `resolve_b` 里修好）。
- 搜 `movk x16, #disc, lsl #48` 时掩码不能误清 `Rd` 字段；用 `((w>>5)&0xffff)==disc` 且 `((w>>21)&3)==3` 判断。
- `mov x17, #0x5e0` / `#0x110` 这类常数是 **PAC 鉴别码**（配合 `movk x17, ..., lsl #48` 或 `braa`），不是结构体偏移，搜索字段访问时勿误匹配。
- 内核里通过 `[provider+0x1858]` 管理器的 `+0xe8` 分发调用回调时，回调地址是 `pacia`（上下文 `0xbd41`）签名的；而直接调用以 `pacibsp` 为入口的内核普通函数（如 `0x33d64`、`0x47240`）时，用 `callKernel4` 中的 `paciza x8; blraaz x8`（在内核态用当前 IA key 自签自验）是可行的。

### 9.2 用户态 `u_cache.py` 的已知局限（重要）

- `u_cache.py` 里的 `rd(va, n)` **第二个参数是长度 `n`，不是结束地址 `hi`**（本次分析中曾因误传 `uc.rd(lo, hi)` 导致 `va2off` 检查 `va+n <= b` 失败返回空字节）。
- `dyld_global_index.pkl` 的 `subcaches[].h` 对多数 `maps` 非空的子缓存是**磁盘文件偏移**（如 `0x2ecf33000` 指向 `dyld_v1  arm64e` 头），但对 `maps` 为空的条目不是；`maps` 主要只列了 `fo=0` 的主映射块，部分 `__DATA_CONST` / `__DATA_DIRTY` 子缓存有多条 map（如 `sc.h=0x33f217000`）。
- `__LINKEDIT`（`0x28a0fc000`）不在 `sc.maps` 里，导致 `uc.rd` 读不到 `__LINKEDIT` VA；export trie（`x['exports'] = (0x1c95420, 0x1260)`）和 `symtab`（`(symoff=0x51f5f90, nsyms=1016, stroff=0x81ed1c0, strsize=0x2b8c19c)`）的文件偏移基准未完全对齐成功，**导出符号名表未解析出来**（`out/iomfb_exports.pkl` 是失败结果，勿用）。
- 但 IOMFB 自身 `__text` 和 `__AUTH_CONST`（如 `0x2831aea20` 表）通过 `uc.rd` 读取是正常且准确的。跨框架调用 `IOMobileFramebufferRelbufInfo` 的导入 GOT 槽在磁盘上是 **bind ordinal 格式**的 chained fixup（不是预绑定目标 VA），因此直接按目标地址值扫 `__DATA_CONST` 扫不到调用方；要定位调用方建议在真机 backboardd 进程内解析 dyld `all_image_infos` 后搜索调用指令或挂钩 `IOMFB+0x27174`。

---

## 10. 一句话总结当前局面

`alink7h2` 没有任何崩溃，卡在静态 logo 的直接原因是我们自己的 `H` 扫描器 `vm_map_region_recurse_64` 遍历失效（`scanned=0MB`）根本没找到 `H`；而原生 backboardd 之所以也没建立 type 7 链，是因为 **`IOMobileFramebufferRelbufInfo` 依赖 IORegistry 属性 `SupportRelbufInfoCb`，而当前内核驱动没有设置该属性**，导致 backboardd 的原生注册在进入 `link72` 前就被拒绝（`0xe00002c7`）。下一步围绕 **(a) 补 `SupportRelbufInfoCb` 属性让原生注册走通**，或 **(b) 修好内存遍历找到真 `H` 并从 backboardd 抓取原生 `paciza` 回调 `cb`/`ctx` 后补齐挂链** 两条路推进即可验证出帧能否突破 4 帧。
