# UniXNU gts7xlwifi — iPadOS 17.7.11 驱动移植记录

## 设备型号

- 设备：Samsung Galaxy Tab S7+ Wi‑Fi（型号 SM‑T970，代号 gts7xlwifi，SoCQualcomm SM8250 / Adreno 650）
- 目标系统：iPadOS 17.7.11（21H461），UniXNU（XNU）+ 上游 UniXNU gts7xlwifi 设备仓
- 屏幕：S6TUUM3_AMSA24VU01_WQXGA 双 DSI 面板

## 采用的方案

- 启动链：TWRP → `adb push` → 本地 `dd` 写入 `cache` 分区 → sha256 回读校验 → 清 `misc` → `sysrq b` 冷启动（UEFI 菜单 → XNU）。该方式为唯一验证过的干净冷启动路径。
- 驱动/内核改动以 `package/` 源码 + 交叉编译（XNU 官方编译参数）→ 替换 `libNativeLegacyDisplay.late.a` / `libBootProgress.a` / `libShengPlatformPower.a` → `build-xnu-4k-baseline.sh` 重链 → prelink 生成 `kernel.macho` → mtools 写入 FAT 镜像。
- 收音/显示等启动参数通过 payload 内 `EFI/UniXNU/unixnu.toml` 的 `args` 行下发（上限 1023 字节）。

## 本阶段完成的改动

- **音频（drivers11f/11h）**：HAL 插件设备名改为 `iPad Speaker`；传输类型保留 `Thunderbolt`（`BuiltIn` 会导致没有声音服务）。
- **钥匙串持久化目录（drivers11h）**：`bsd/kern/kern_exec.c` 启动时创建 `/private/var/keychains`、`/private/var/keybags`（0755）。
- **关机（drivers11i）**：`ShengPlatformPower.cpp` halt 分支不再依赖 PSCI SYSTEM_OFF；`BootReset.c` 新增 `boot_reset_pon_shutdown()`，经 SPMI 将 PM8150 PON 配为 `PON_POWER_OFF_SHUTDOWN`（`PS_HOLD_RST_CTL(0x5a)` type=4、`PS_HOLD_RST_CTL2(0x5b)` bit7 使能，回读校验通过后才写 `PS_HOLD(0x0c264000)=0`），与参考实现（UniXNU-t970 `pong-power-off.patch`）一致。
- **电源键长按（drivers11j）**：`ButtonProbe.cpp` 增加时间型状态机：仅按 Power 时压住 450 ms，持续按住则合成 `Power|VolumeUp` 并至少保持 1700 ms（iPadOS 17 home-button-type=2 的关机滑块和弦）；短按变成 150 ms Power 脉冲；物理和弦与音量键直通。遥测 `BTNKEY … ch= tap=`。
- **120Hz（drivers11k，opt-in）**：`BacklightProbe.cpp` 新增 `t970-hz=120/60`：发送面板 DCS `0x60 0x20`/`0x60 0x00`，并将 INTF1/2 tear-check `SYNC_CONFIG_VSYNC(0x288)` 低 19 位设为 `19.2MHz/(1912×Hz)`（120→83）。11k 的 payload 默认 `vsync=120` + `t970-hz=120`（args 1009B）。
- **drivers11l**：与 11k 同内核，仅把 payload 参数改回 `vsync=60` 并移除 `t970-hz=120`，默认恢复 60Hz。

## 当前现状（实测）

| 项目 | 状态 |
| --- | --- |
| 启动/显示/触控/S Pen/Wi‑Fi | 正常（60Hz 下） |
| 音频输出 | 正常；控制中心设备名 "iPad Speaker"，图标仍为音箱样式 |
| 120Hz（drivers11k） | 面板命令与 DPU 行计数已切换成功（`DPUST> hz=120 dcs=0 v180053`），但 GPU fence 超时约 40%，滑动与前后台切换掉帧更严重；11l 已回退默认 60Hz |
| 电源键长按 | 和弦合成成功（`BTNKEY p=1 last=6 ch=1`），关机滑块出现 |
| 滑动关机 | 仍会掉入 9008（11j/11k 实测）；PON 关机配置是否生效尚未从持久化内核日志确认，问题暂时搁置 |
| 蓝牙 | 控制器固件与 bluetoothd 可运行，Settings 可打开蓝牙；**配对仍失败**，每次启动蓝溅 `FindLocalMacAddress Deleting local address from plist` |
| 手势流畅度 | 60Hz 下后台切前台/设置回主页仍有掉帧；网页偶发短横线 |

## 待解决的问题

1. **蓝牙配对**：确认是否为 `bluetoothd --volatile-root-keys` + 占位 KeyStore 导致根密钥/链路密钥不落盘；检查 Data 上 `keychain-2.db`/`systembag.kb` 是否存在；必要时移植官方完整方案中的 `vendor_routing` 与 `capability_adapter`（QcaBTType0.dylib）。
2. **滑动关机 9008**：进 TWRP 后只读拉取 winre 持久化内核日志（`read-boot-log.py`）查看 `T970PlatformPower: pon… rc=`，定位 PON 配置失败点（SPMI/APID）或 PON 成功但复位路径问题。
3. **120Hz/掉帧**：需优化 GPU 合成/拷贝路径（AdrenoMetal/Turnip 及 DPU fence 等待）后再启用 `t970-hz=120`。
4. **音频图标**：仍显示音箱图标（Transport 仍为 Thunderbolt）。
5. **磁吸键盘（EF‑DT970）**：Pogo CONN=0、MCU 无响应、scan=none，待确认硬件在 Android 下是否正常工作。
6. **网页短横线**：GPU/渲染路径问题，未定位。

## 目录内容

- `scripts/patch-drv11i.py`：PM8150 PON SHUTDOWN 关机补丁
- `scripts/patch-drv11j.py`：电源键长按和弦补丁
- `scripts/patch-drv11k.py`：120Hz（opt-in）补丁
- `scripts/compile-drv11j.py`、`scripts/compile-drv11k.py`：ButtonProbe / BacklightProbe 编译脚本
- `scripts/make-drivers11i.py` … `make-drivers11l.py`：内核链接、prelink 与镜像打包脚本（需配合本机 WSL 构建树使用）

镜像产物（未上传）：

| 镜像 | sha256 |
| --- | --- |
| `cache-payload-drivers11j.img` | `9e5e53cc22c6eea87187708324c35d4cf511fc86dbfd88b46a488897f4cc5c78` |
| `cache-payload-drivers11k.img` | `85743fd0444babf085611364ee0214b084675248e0b5a0d63da9fcb28d86c41b` |
| `cache-payload-drivers11l.img` | `3a4c0356f157c38da6009aa0d6602895269a6c4a84148c1a88c63bf385453db0` |
