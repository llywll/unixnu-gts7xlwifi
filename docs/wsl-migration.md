# 迁移 WSL2 Ubuntu 到 E 盘

本工作区 C 盘只剩 23 GB，而 `setup-toolchain.py` 要从源码编译 LLVM（数 GB 临时
文件 + 数 GB 安装产物），WSL 的 `ext4.vhdx` 也在 C 盘。先把发行版整体迁到
E 盘（可用 113 GB），再装工具链。

> **状态更新（17:08）**：`wsl.exe` 已从「安全中心 → 命令安全 → 程序黑名单」
> 移除，AI 会话现在能执行 WSL 命令（`wsl -l -v` 已验证通过）。但迁移后
> 出现 `E_ACCESSDENIED`，见**第七节**；涉及 UAC 提权的权限修复仍需你在
> 自己的管理员终端执行。

## ⚠️ 此操作非常危险，可能导致不可逆的数据丢失！

迁移会**移动** `ext4.vhdx`（C 盘原文件会消失），并强制关闭所有 WSL 实例。
受影响的文件与配置：

| 对象 | 当前位置 | 风险 |
| --- | --- | --- |
| `ext4.vhdx` (1.7 GB) | `C:\Users\a1598\AppData\Local\Packages\CanonicalGroupLimited.Ubuntu_79rhkp1fndgsc\LocalState\` | 移动过程中断电/中断可能损坏发行版 |
| 发行版注册项 | `HKCU\Software\Microsoft\Windows\CurrentVersion\Lxss\{fcb2ef60-…}` | `--import` 方案会新建 GUID，`--unregister` 会删除原项 |
| WSL 内全部数据 | `/home`、已装包、`/etc/wsl.conf` | 若误用 `--unregister` 且无备份，全部丢失 |

**因此本方案的三条硬约束**：

1. **先备份**：脚本会先把 `ext4.vhdx` 字节级复制到 `E:\WSL\backup\` 并做
   SHA-256 校验，校验不过就中止，绝不开始移动。
2. **不注销、不删除**：只用 `wsl --manage --move`，脚本里**没有**
   `wsl --unregister`、`Remove-Item` 或任何删除动作。
3. **要你确认**：脚本会打印完整计划并要求输入 `YES` 才继续。

运行前请自行保存 WSL 里正在编辑的文件。

## 一、为什么选 `--manage --move`

| | `wsl --manage --move`（推荐） | `wsl --export` + `--import` |
| --- | --- | --- |
| 虚拟磁盘 | 直接移动，C 盘释放空间 | 导出 tar → 新建 vhdx，C 盘旧文件仍在 |
| 默认用户 | **保留** (`DefaultUid=1000`) | 丢失，导入后默认 root，需手动恢复 |
| 发行版 GUID / `wsl.conf` | 保留 | 新建，需 `wsl --set-default` |
| 是否注销旧发行版 | 不需要 | 必须 `--unregister` 才释放 C 盘空间（不可逆） |
| 风险 | 低（有备份可回退） | 中（多一步破坏性注销） |

`wsl.exe` 版本 10.0.26100.9949、系统 build 26300，支持 `--manage --move`。
若该命令在你的环境报错，再用第二套降级方案。

## 二、推荐做法：运行迁移脚本

脚本位置：`UniXNU-gts7xlwifi/scripts/migrate-wsl.ps1`（纯 ASCII，无中文路径）。

在**你自己的** PowerShell 里：

```powershell
cd C:\Users\a1598\WorkBuddy\2026-12-05-23-58-05\UniXNU-gts7xlwifi
powershell -ExecutionPolicy Bypass -File .\scripts\migrate-wsl.ps1
```

可改目标：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\migrate-wsl.ps1 -TargetDir D:\WSL\Ubuntu
```

脚本做的事，按顺序：

1. 从注册表找到 `Ubuntu` 的 `BasePath`，确认是 WSL2、确认 `ext4.vhdx` 存在。
2. 检查目标盘剩余空间 ≥ 2.5 × vhdx；检查目标目录为空。
3. 打印计划，等你输入 `YES`。
4. `wsl --shutdown`，复制 `ext4.vhdx` 到 `E:\WSL\backup\ext4.vhdx.before-move`，
   比对两份 SHA-256。
5. `wsl --manage Ubuntu --move E:\WSL\Ubuntu`。
6. `wsl -l -v` + 进发行版验证 `whoami` / `uname -r` / `df -h /`。

失败时脚本会打印错误并**保留原状**（备份已在），不会自动尝试注销。

等价的手工命令（不想跑脚本就用这个）：

```powershell
wsl --shutdown
New-Item -ItemType Directory -Force E:\WSL\backup, E:\WSL\Ubuntu
Copy-Item "C:\Users\a1598\AppData\Local\Packages\CanonicalGroupLimited.Ubuntu_79rhkp1fndgsc\LocalState\ext4.vhdx" E:\WSL\backup\ext4.vhdx.before-move -Force
wsl --manage Ubuntu --move E:\WSL\Ubuntu
wsl -l -v
```

## 三、降级方案：`--export` / `--import`（仅当 `--move` 不可用）

```powershell
wsl --shutdown
New-Item -ItemType Directory -Force E:\WSL\backup, E:\WSL\Ubuntu
wsl --export Ubuntu E:\WSL\backup\ubuntu.tar
wsl --import Ubuntu-New E:\WSL\Ubuntu E:\WSL\backup\ubuntu.tar --version 2
wsl -d Ubuntu-New -e sh -c 'whoami; df -h /'
wsl --set-default Ubuntu-New
```

**三个必须注意的坑**：

- 导入后默认用户是 **root**（原 `DefaultUid=1000` 丢失）。恢复方式二选一：
  - 在 WSL 内写 `/etc/wsl.conf`：
    ```ini
    [user]
    default=<原用户名>
    ```
    然后 `wsl --terminate Ubuntu-New` 重进；
  - 或 `ubuntu.exe config --default-user <原用户名>`。
  原用户名可在迁移前用 `wsl -d Ubuntu -e whoami` 查到，**建议先记下来**。
- **不要立刻 `wsl --unregister Ubuntu`**。先用 `Ubuntu-New` 跑一两天、确认
  `/home` 数据完整、`ssh` key、已装软件都在，再手动注销旧发行版释放 C 盘。
  注销是不可逆的删除操作。
- `ubuntu.tar` 本身就是一份完整备份，别删。

## 四、验证清单

```powershell
wsl -l -v                       # Ubuntu 应为 Running/Stopped, VERSION 2
wsl -d Ubuntu -e whoami          # 应仍是原来的用户名，不是 root
```

```sh
# WSL 内
df -h /                          # ext4 根分区应显示新盘的容量空间
cat /etc/os-release              # Ubuntu, glibc
python3 --version                # >= 3.11
```

再确认 C 盘：`ext4.vhdx` 已从 `LocalState` 移走，C 盘可用空间回升约 1.7 GB，
且后续 LLVM 构建会消耗 E 盘而非 C 盘。

## 五、回退

若迁移后 WSL 起不来：

```powershell
wsl --shutdown
# 用备份的 vhdx 覆盖回去，或重新 import：
wsl --import Ubuntu-Recovered C:\WSL\Recovered E:\WSL\backup\ext4.vhdx.before-move --version 2
```

注意 `--import` 需要 tar 格式；字节级 `ext4.vhdx.before-move` 更适合直接替换
`ext4.vhdx` 文件（先 `wsl --shutdown`，把备份拷回原 `LocalState\ext4.vhdx`）。
除非万不得已，不要删除 `E:\WSL\backup\` 里的备份。

## 六、迁移后继续编译（衔接 build-handoff-windows.md）

`ext4.vhdx` 是动态增长盘，把仓库和工具链放进 WSL 原生 ext4 才会真正吃到 E 盘空间：

```sh
# 在 WSL 里，仓库务必放在 ~/ 而不是 /mnt/c
mkdir -p ~/unixnu
cp -a /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU ~/unixnu/
cp -a /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU-gts7xlwifi ~/unixnu/
cd ~/unixnu/UniXNU
sudo python3 scripts/linux/setup-toolchain.py /opt/unixnu-linux
```

空间预算参考：LLVM 构建临时目录数 GB、`/opt/unixnu-linux` 数 GB、两个仓库
约 2 GB、构建输出数 GB；E 盘 113 GB 足够。工具链若不想放 `/opt`，用
`UNIXNU_TOOLCHAIN=/mnt/e/unixnu-linux` 并在后续每个 `./unixnu` 命令前 export。

代理继续用 `127.0.0.1:7897`（WSL2 默认开启 localhostForwarding；不通就换
默认网关 IP，脚本会自动尝试）。完整编译命令见
`docs/build-handoff-windows.md` 第四节。

**迁移后直接运行一键引导脚本**（已经把本节步骤、工具链安装、kernelcache
复用、`defconfig`/`status` 全部封装，幂等可断点续跑，且不删除任何东西）：

```sh
wsl -d Ubuntu -e bash /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU-gts7xlwifi/scripts/setup-wsl-build.sh
```

> `df -h /` 在 WSL2 里会显示约 955G 可用，那是**稀疏 vhdx 的虚拟容量**，
> 不是物理空间。真实上限是宿主 E 盘（迁移后约 108 GiB 可用），引导脚本
> 检查的是 `/mnt/e` 而不是 `/`。

## 七、迁移后 `E_ACCESSDENIED`（实测 2026-12-06 17:08）

**症状**：`wsl -l -v` 正常（`* Ubuntu Stopped 2`），但启动发行版报

```
无法将磁盘"E:\WSL\Ubuntu\ext4.vhdx"附加到 WSL2: 拒绝访问。
错误代码: Wsl/Service/CreateInstance/MountDisk/HCS/E_ACCESSDENIED
```

**只读诊断实测**：

| 检查 | 结果 |
| --- | --- |
| `icacls ext4.vhdx` | `Administrators:(I)(F)` / `SYSTEM:(I)(F)` / `Authenticated Users:(I)(M)` / `Users:(I)(RX)` |
| `(Get-Acl).Owner` | `BUILTIN\Administrators` |
| 独占 `ReadWrite` + `FileShare.None` 打开 | 成功 → 文件未被占用、无只读/加密属性 |
| 注册表 | `BasePath=E:\WSL\Ubuntu`、`Version=2`、`Flags=15`、`DefaultUid=1000` 正常 |
| `Attributes` / 卷 | `Archive`；E: NTFS、Fixed、Healthy |
| `wsl --shutdown` 后重试 | 仍失败（exit=-1） |
| AI 会话令牌 | `over_agn\a1598`，`IsAdmin=False`（非提升） |

**根因**：`migrate-wsl.ps1` 是在**提升的管理员 PowerShell** 里执行的，
`--manage --move` 跨卷移动使 vhdx 继承新目录 ACL，所有者变成
Administrators 组、当前普通用户只有 `Modify`。WSL2 的 HCS 需要以 VM
身份完全控制地附加磁盘：在提升令牌下（迁移脚本末尾验证时）能成功，
在**非提升令牌**下就 `E_ACCESSDENIED`。这也解释了为什么脚本里
`whoami=over_agn` 验证通过、之后换个会话就起不来。与微软 Q&A、
脚本之家记录的「迁移到非系统盘后拒绝访问」完全一致。

**修复**（**必须以管理员身份运行**；普通终端 `icacls /grant` 会被拒）：

```powershell
wsl --shutdown
icacls "E:\WSL\Ubuntu\ext4.vhdx" /grant "a1598:(F)"
icacls "E:\WSL\Ubuntu" /grant "a1598:(OI)(CI)(F)"
icacls "E:\WSL\Ubuntu\ext4.vhdx" /setowner "a1598"
wsl -d Ubuntu -e whoami
```

`a1598` 换成你的 `$env:USERNAME`（本机 `whoami` = `over_agn\a1598`）。
`(OI)(CI)(F)` 让目录内新建文件也继承完全控制，避免复发。此操作**只增加
ACE、不删除任何条目、不改动 vhdx 内容**；`E:\WSL\backup\ext4.vhdx.before-move`
备份始终保留。

验证通过后 AI 会话即可直接 `wsl -d Ubuntu -e ...`，接手运行
`scripts/setup-wsl-build.sh`。注意 `setup-toolchain.py` 需要 sudo：若 WSL 内
未配置 NOPASSWD，仍需在交互终端输入一次密码（或先 `sudo -v`）。
