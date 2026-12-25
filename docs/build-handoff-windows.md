# 交接：Windows 侧已就绪产物 / WSL Ubuntu 侧续编译

本工作区在 Windows 上完成了「下载数据 + 从 SM-T970 提取专有固件 + 生成 GPU 固件
源文件 + 构造 GPU 固件 addon」。**后续编译应在本机 WSL2 Ubuntu 里继续**：UniXNU
官方支持 macOS 与 Linux 两种宿主，`docs/zh/guide/requirements.md` 明确写了
「构建驱动支持 macOS 和 Linux」，并提供了 glibc Linux 专用工具链安装脚本。
Windows 原生环境不是受支持宿主。

> 2026-12-06 修订：初版曾写「需 macOS / WSL 被禁用 / 需 Mu-Silicium UEFI」，
> 三处均已按仓库源码与本机实测更正，见第二、三、五节。

## 一、本轮（Windows）新增/确认的产物

| 产物 | 路径 | 说明 / 校验 |
| --- | --- | --- |
| GPU 内核固件 C 源 | `package/GpuFirmwareA650.c` (261 KB) | `scripts/gen-gpu-firmware-a650.py` 生成，`--check` 通过。三个符号 `native_gpu_{gmu,sqe,zap}_firmware[_size]`（41548 / 31632 / 13964 字节），被 `package/GpuProbe.cpp` 弱引用，编译进 kernel package |
| GPU 固件 addon 片段 | `.cache/firmware/gpu/gpu-firmware.addon` (16,912,576 B) | NGPUADD2，11 个固件，SHA-256 `9589eef58ba8292ab0828df96099ffa70a1f1d7fe35ae625d846dcdd5db29a4a`。用 UniXNU `addon-add-dir.py` 解析器回读校验通过 |
| 打包脚本 | `scripts/pack-gpu-firmware-addon.py` | 可重跑、`--check` 幂等；`--out` 可指定输出 |
| 解压后的 kernelcache | `.cache/ipsw/extract/kernelcache.decompressed` (46,415,872 B) | 用 `lzfse` 纯 Python 解码 IM4P→LZFSE→Fat→arm64 slice，SHA-256 `f18b4df865405f2a287b84977d7aca745e056d656d9fc9df1662970ce2969de7`，与 `board.toml` 的 `kernelcache_sha256` pin **完全一致** |
| 补齐的运行时固件 | `.cache/firmware/bt/{htbtfw20.tlv,htnv20.bin}`、`.cache/firmware/slpi/slpi.mbn` (7,446,528 B) | 从 `apnhlos` 分区 / `vendor/firmware` 拉取；slpi 由 `squash-mdt.py` 合成（21 段）。`proprietary-files.txt` 未列但系统运行时会读 |

`proprietary-files.txt` 的 14 个固件已全部校验：11 个 SHA-256 一致，3 个
(`gpu/a650_zap.mdt`、`gpu/a650_zap.b01`、`adsp/adsp.mbn`) 与仓库记录不同——这是
**本机平板分区里的实际固件版本**，非传输错误，`GpuFirmwareA650.c` 和 addon 已按
实际文件生成。

### GPU 固件 addon 内的路径（相对内核写入根 `/private/var/ngpu/`）

```
firmware/qca6390/amss20.bin      firmware/qca6390/m3.bin
firmware/qca6390/bdwlan.elf      firmware/qca6390/bdwlan.e05
firmware/qca6390/bdwlan.elf1     firmware/qca6390/bdwlan.elf2
firmware/qca6390/regdb.bin       firmware/qca6390/htbtfw20.tlv
firmware/qca6390/htnv20.bin      firmware/adsp/adsp.mbn
firmware/slpi/slpi.mbn
```

对齐 `package/T970WifiStack.cpp` (`kFirmwareRoot`)、`T970Bluetooth.cpp`、
`T970WifiProbe.cpp` (stage 5)、`T970Adsp.cpp`、`T970Sensors.cpp` 的读取路径。

## 二、WSL Ubuntu 是否可行：可行，且是官方支持路径

### 仓库侧的 Linux 支持（源码依据）

| 位置 | 内容 |
| --- | --- |
| `scripts/unixnu/cli.py:365` | `platform.system() == 'Linux'` 分支，提示内核步骤走 `scripts/linux/setup-toolchain.py` |
| `scripts/unixnu/kernel.py:86` | `linux_env()` 完整实现：检查 `/opt/unixnu-linux` 下 clang/ld64/migcom/iig/lzfse，设置 `CLT_PREFIX`、`CROSS_CLANG`、`CCC_OVERRIDE_OPTIONS` 等 |
| `scripts/build-xnu-4k-baseline.sh:71,158` | `if [ "$(uname -s)" = Linux ]` 分支，调用 `scripts/linux/prepare-xnu.py source|libs`，用上游 clang + GNU 工具替代 Xcode |
| `scripts/linux/setup-toolchain.py` | 以 root 运行一次，从源码构建带 `__builtin_xnu_type_*` 的 clang、cctools-port ld64、mig、iig、lzfse，并安装 `xcrun`/`plutil`/`codesign` shim；**`apt` 明确支持 Ubuntu**；要求 `glibc`（Ubuntu 满足） |
| `scripts/unixnu/ipsw.py:393` | 若 `out/ipsw/<build>/kernelcache.decompressed` 已存在且 SHA-256 匹配 board pin，**直接返回**，连 lzfse 都不需要 |
| `scripts/unixnu/userdata.py:65` | 非 Darwin 走纯 Python `udif.Image(...).blocks()`，**不需要 `hdiutil`** |
| `scripts/linux/codesign` | no-op shim，满足 XNU makefile 的 `HOST_CODESIGN` |

`docs/zh/guide/requirements.md:75`：userdata 步骤可在 Linux 上运行；只有
`--skip-setup` 和 `seed-data-grow` 需要 macOS。

### 顺带解决 Windows 的两个硬阻塞

- `os.symlink` `WinError 1314`：WSL2 的原生 ext4 文件系统正常支持符号链接。
- Mu_Basecore 超过 260 字符的 MAX_PATH：ext4 路径上限 4096 字节，无此限制。

**前提：仓库必须放在 WSL 原生 ext4 目录（如 `~/UniXNU`），不要直接
`cd /mnt/c/...` 编译**——DrvFS 的符号链接、大小写与 IO 行为都不适合构建。

### 本机实测状态

- 注册表 `HKCU\...\Lxss`：`distro: Ubuntu version=2 state=1`，WSL2 Ubuntu 已注册。
- `C:\Users\a1598\AppData\Local\Packages\CanonicalGroupLimited.Ubuntu_79rhkp1fndgsc\LocalState\ext4.vhdx`
  存在（1.7 GB，2026-12-06 16:33 有写入）。
- `C:\Windows\System32\wsl.exe` 存在。
- `wsl.exe` 原在 AI 会话的「安全中心 → 命令安全 → 程序黑名单」中，
  2026-12-06 17:07 用户已移除，`wsl -l -v` 验证通过。但随后启动发行体
  因 vhdx ACL 报 `Wsl/Service/CreateInstance/MountDisk/HCS/E_ACCESSDENIED`，
  修复见 `docs/wsl-migration.md` 第七节（需管理员终端执行一次）。

### 三个真实障碍（不是「装了 WSL 就能一键跑完」）

1. **工具链要从源码编译 LLVM**：`setup-toolchain.py` 需要 root、apt、`git fetch`
   网络（继续用代理 `127.0.0.1:7897`），注释明确写「llvm-project build tree takes
   several GB」「编译 Clang 占用主要安装时间」，实际是数小时量级。
2. **磁盘空间紧张**：C 盘 200G 已用 178G，仅剩 **23G**（89%）；WSL 的
   `ext4.vhdx` 也在 C 盘。D 盘有 110G、E 盘有 113G 可用。建议先把 WSL 发行版
   迁到 D/E（`wsl --export` / `--import`），或至少腾出 30G 以上，再装工具链。
3. **板级外部输入仍缺**（详见第五节），与宿主平台无关。

## 三、Windows 原生环境为什么不行（实测阻塞，非缺数据）

1. `unixnu build kernel/package` 第一步 `tree.assemble` 用 `os.symlink`，Windows 报
   `WinError 1314 客户端没有所需的特权`（开发者模式 `AllowDevelopmentWithoutDevLicense=0`）。
2. 即便把 symlink 降级为复制绕过，Mu_Basecore 存在超过 **260 字符 MAX_PATH** 的路径，
   `copytree` 直接失败。
3. CLI 明确提示「developed and tested on macOS and Linux only」，Windows 下无
   `xcodebuild` / iPhoneOS SDK / Linux 工具链 / bash 构建脚本环境。
4. IPSW 的 kernelcache 解压在 Windows 缺 `compression_tool`（macOS）与 `lzfse`
   (Linux)；本轮已用纯 Python `lzfse` 解出并校验，产物可直接复用。

因此**没有**伪造「编译成功」或未验证的中间产物：诊断后已清理半成品 `tree/`，
`defconfig`/`unixnu.lock` 保持可用。

## 四、WSL Ubuntu 侧继续编译（主线）

**迁移已完成（2026-12-06 16:48）**：`Ubuntu` WSL2 已迁到 `E:\WSL\Ubuntu`，
注册表 `BasePath` 已更新，C 盘原 vhdx 已移走，默认用户 `over_agn` 保留，
字节级备份在 `E:\WSL\backup\ext4.vhdx.before-move`。迁移脚本与验证记录见
`docs/wsl-migration.md`。

### 方式 A：一键引导脚本（推荐）

`scripts/setup-wsl-build.sh` 封装了本节全部命令，**幂等、可随时中断后重跑**：
环境检查 → 代理验证 → 复制两个仓库到 `~/unixnu`（原生 ext4）→ 安装
`/opt/unixnu-linux` 工具链 → 校验并复用 `kernelcache.decompressed` →
`defconfig` / `status --json` → 打印剩余 MISS 输入清单。它**不会**在缺少
owner 输入时盲目跑完整编译，也不含任何删除/注销动作。

```sh
wsl -d Ubuntu -e bash /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU-gts7xlwifi/scripts/setup-wsl-build.sh
```

覆盖默认值：`SKIP_TOOLCHAIN=1`（工具链已装好）、`RUN_BUILD=1`（补齐输入后
尝试编译 kernel/package）、`UNIXNU_WORK`、`UNIXNU_TOOLCHAIN`、`UNIXNU_PROXY`。
LLVM 首次编译可能持续数小时，日志写到 `~/unixnu-toolchain.log`；脚本会提示
输入 sudo 密码。

### 方式 B：手工命令

以下命令在 **WSL 内**执行。AI 会话现已能调用 `wsl.exe`（黑名单已移除），
但涉及 sudo 密码交互的步骤仍建议在你自己的终端运行：

```sh
# 0) 进入 WSL，确认是 Ubuntu / glibc / WSL2
wsl -d Ubuntu
cat /etc/os-release; uname -r
python3 --version            # 需要 >= 3.11

# 1) 代理（WSL2 默认开启 localhostForwarding；先验证，不通就换主机 IP）
export HTTP_PROXY=http://127.0.0.1:7897 HTTPS_PROXY=http://127.0.0.1:7897
curl -I -x "$HTTP_PROXY" https://github.com || \
  export HTTP_PROXY="http://$(awk '/nameserver/{print $2;exit}' /etc/resolv.conf):7897" \
         HTTPS_PROXY="$HTTP_PROXY"
# sudo 下保留代理
alias sudo='sudo env HTTP_PROXY="$HTTP_PROXY" HTTPS_PROXY="$HTTPS_PROXY"'

# 2) 把两个仓库放进 WSL 原生 ext4（不要在 /mnt/c 下编译）
mkdir -p ~/unixnu && cp -a /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU ~/unixnu/
cp -a /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU-gts7xlwifi ~/unixnu/
cd ~/unixnu/UniXNU

# 3) 一次性安装 Linux 工具链（root；耗时数小时，占数 GB）
python3 scripts/linux/setup-toolchain.py --print-packages
sudo python3 scripts/linux/setup-toolchain.py /opt/unixnu-linux
python3 scripts/linux/setup-toolchain.py --check
# 若 /opt 空间不足：改用 UNIXNU_TOOLCHAIN=/mnt/d/unixnu-linux，并在后续每步 export 同名变量

# 4) 复用已校验的 kernelcache，跳过 compression_tool / lzfse 解码
export UNIXNU_KERNELCACHE=~/unixnu/UniXNU-gts7xlwifi/.cache/ipsw/extract/kernelcache.decompressed
# 或按驱动缓存约定放到 out/ipsw/<build>/kernelcache.decompressed

# 5) 补齐 GPU addon（关键：不能直接用固件片段当 gpu.addon，会丢 Metal 插件）
#    在有 Xcode 的 macOS 或 CI 上先产出 full.addon，再：
python3 scripts/make-gpu-addon.py --publish full.addon
python3 scripts/addon-add-dir.py full.addon gpu.addon \
    --addon ~/unixnu/UniXNU-gts7xlwifi/.cache/firmware/gpu/gpu-firmware.addon
cp gpu.addon ~/unixnu/UniXNU-gts7xlwifi/.cache/firmware/gpu/gpu.addon
# 内核启动时 t970-gpu-addon-embedded.patch 把 addon 内文件写入
# /private/var/ngpu/firmware/...（Data 卷），即「把 GPU 固件装到系统里」。
# GpuFirmwareA650.c 会随 kernel package 一起编译链接。

# 6) 编译主链
export UNIXNU_DEVICE=~/unixnu/UniXNU-gts7xlwifi
export UNIXNU_IPSW=<IPSW 路径>            # .cache/ipsw/iPad_Pro_HFR_17.7.11_21H461_Restore.ipsw
./unixnu defconfig gts7xlwifi_defconfig -D "$UNIXNU_DEVICE"
./unixnu status --json -D "$UNIXNU_DEVICE"   # 先核对设备/OS profile/源码路径
./unixnu build kernel   -D "$UNIXNU_DEVICE"
./unixnu build package  -D "$UNIXNU_DEVICE"
./unixnu build firmware --uefi "$UNIXNU_UEFI" -D "$UNIXNU_DEVICE"
./unixnu build payload  --trust-cache <trust cache> \
    --data-ramdisk <seed> --unique-chip-id <hex> -D "$UNIXNU_DEVICE"
./unixnu bootimg -D "$UNIXNU_DEVICE"
```

`board.toml` 的 `[kernel] archives` 全部是 `.py` 脚本，无 macOS 专属调用；
`CLANGPDB` 固件步骤在 Linux 下用 apt 的 clang/lld（`scripts/unixnu/util.py:93`
会校验两者版本匹配，apt 同批安装即可）。

## 五、仍需补的输入 / 少数 macOS 专属环节

与宿主平台无关、当前工作区仍缺：

| 输入 | 依据 | 状态 |
| --- | --- | --- |
| `.cache/firmware/root-policies` | `board.toml:29` `build-root-policy-archive.py --policies ...` | **目录实测为空**，需 owner 提供 |
| owner trust bundle（含 NativeAdrenoMetal / Turnip CDHashes） | `board.toml:129-134` 注释，`UniXNU-fft scripts/make-owner-trust-bundle.py` | 未产出 |
| Data ramdisk seed、`--unique-chip-id`、trust cache 包 | `docs/zh/guide/requirements.md` 外部输入表 | 未产出 |
| Renegade edk2 UEFI 树 `--uefi` | `board.toml:96-102` | 工作区无 `firmware-t970`；**注意是 GCC5 的 Renegade 树，不是 Mu-Silicium CLANGPDB**，FD 由外部 `tools/wrap-raw.py` 包装，包装与外层 selector 不在此构建内 |
| 完整 GPU userspace addon / Metal 插件 | `scripts/build-adreno-metal-plugin.py`（真 `codesign`/`lipo`）、`add-gpu-plugin-data.py`（`hdiutil` 挂加密 DMG） | 未产出；**GPU 固件部分不依赖它** |

**仅 `hdiutil` 专属**：`--skip-setup`（`scripts/seed-data-skip-setup.py` 读写挂载
APFS Data 种子）与 `seed-data-grow`（种子扩容）。`docs/zh/guide/requirements.md:32`
给出的替代方案是用 GitHub macOS runner 跑这几步，再把产物拿回 WSL 组装，
不需要本地 Mac。

## 六、平板现状

平板已解锁 Bootloader、刷入 TWRP 3.7.1（`gpu-addon=1` 等 boot-arg 在
`board.toml`）。分区表仍是标准三星 Android 布局，**尚未安装 UniXNU iPadOS 卷**
（无 ESP sda37 / root sda39 / Data 容器），固件提取用的 `apnhlos` 分区可正常挂载。
系统镜像编译完成后才需要做实际的刷入/部署。

回 Android 系统：`adb reboot`；重启进 TWRP：`adb reboot recovery`。
