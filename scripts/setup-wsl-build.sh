#!/usr/bin/env bash
# setup-wsl-build.sh - 在 WSL2 Ubuntu 内把 UniXNU 构建环境推进到「工具链就绪」。
#
# 运行方式（在你自己的 Windows 终端，或先 wsl 进入 Ubuntu）：
#   wsl -d Ubuntu -e bash /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU-gts7xlwifi/scripts/setup-wsl-build.sh
# 进入 WSL 后也可以：
#   bash /mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/UniXNU-gts7xlwifi/scripts/setup-wsl-build.sh
#
# 幂等：每阶段检测产物，已完成的自动跳过，可随时中断后重跑。
# 可用环境变量：
#   SKIP_TOOLCHAIN=1   跳过 LLVM 编译（已装好时用）
#   RUN_BUILD=1        在工具链就绪后尝试编译 kernel/package（需先补齐缺失输入）
#   UNIXNU_WORK        仓库在 ext4 里的位置，默认 ~/unixnu
#   UNIXNU_TOOLCHAIN   工具链前缀，默认 /opt/unixnu-linux
#   UNIXNU_PROXY       代理，默认 http://127.0.0.1:7897
#
# 注意：脚本不会自动跑完整个编译 —— 板级仍缺 owner 输入（见末尾报告）。
set -euo pipefail

WIN=/mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05
DEST=${UNIXNU_WORK:-$HOME/unixnu}
UP=$DEST/UniXNU
DEV=$DEST/UniXNU-gts7xlwifi
TOOLCHAIN=${UNIXNU_TOOLCHAIN:-/opt/unixnu-linux}
PROXY=${UNIXNU_PROXY:-http://127.0.0.1:7897}
SKIP=${SKIP_TOOLCHAIN:-0}
RUN=${RUN_BUILD:-0}
KC=$WIN/.cache/ipsw/extract/kernelcache.decompressed
IPSW=$WIN/.cache/ipsw/iPad_Pro_HFR_17.7.11_21H461_Restore.ipsw
KC_PIN=f18b4df865405f2a287b84977d7aca745e056d656d9fc9df1662970ce2969de7

log() { printf '\n[setup] %s\n' "$*"; }
die() { printf '\n[setup] ERROR: %s\n' "$*" >&2; exit 1; }

apply_proxy() {
  export HTTP_PROXY="$PROXY" HTTPS_PROXY="$PROXY" http_proxy="$PROXY" https_proxy="$PROXY"
  export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=http.proxy GIT_CONFIG_VALUE_0="$PROXY" \
         GIT_CONFIG_KEY_1=https.proxy GIT_CONFIG_VALUE_1="$PROXY"
}

log "1/6 环境检查"
[ "$(uname -s)" = Linux ] || die "必须在 Linux (WSL2) 内运行"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' || die "Python 需要 >= 3.11"
for t in git curl python3 sudo; do command -v "$t" >/dev/null || die "缺少 $t"; done
python3 -c 'import platform; print("  libc =", platform.libc_ver()[0], "| arch =", platform.machine())'
# / 是稀疏 vhdx（df 会报 955G 之类），真实上限看宿主 E 盘
[ -d /mnt/e ] || die "找不到 /mnt/e，请确认 WSL 已挂载 E 盘"
E_KB=$(df -Pk /mnt/e 2>/dev/null | awk 'NR==2{print $4}')
E_KB=${E_KB:-0}
[ "$E_KB" -gt $((20*1024*1024)) ] || die "E 盘可用空间不足 20 GiB，请先腾空间"
printf '  E 盘可用: %s GiB（ext4 vhdx 物理上限）\n' "$((E_KB/1024/1024))"
printf '  仓库将复制到原生 ext4 的 %s（不要在 /mnt/c 下编译）\n' "$DEST"

log "2/6 代理连通性"
apply_proxy
if curl -fsS --max-time 10 -x "$PROXY" -o /dev/null https://github.com; then
  printf '  代理 OK: %s\n' "$PROXY"
else
  GW=$(ip route show default | awk '{print $3; exit}')
  [ -n "$GW" ] || die "无法解析默认网关"
  PROXY="http://$GW:7897"
  apply_proxy
  curl -fsS --max-time 10 -x "$PROXY" -o /dev/null https://github.com || \
    die "代理不通：请确认 Windows 侧代理已启动，且允许 WSL 访问（或设置 UNIXNU_PROXY）"
  printf '  改用网关代理: %s\n' "$PROXY"
fi

log "3/6 复制仓库到 WSL 原生 ext4: $DEST"
[ -f "$WIN/UniXNU/unixnu" ] || die "找不到 $WIN/UniXNU"
[ -f "$WIN/UniXNU-gts7xlwifi/board.toml" ] || die "找不到 $WIN/UniXNU-gts7xlwifi"
mkdir -p "$DEST"
for name in UniXNU UniXNU-gts7xlwifi; do
  if [ -d "$DEST/$name/.git" ]; then
    printf '  %s 已存在，跳过\n' "$name"
    continue
  fi
  printf '  复制 %s（DrvFS -> ext4，可能数分钟）...\n' "$name"
  TMP=$(mktemp -d "$DEST/.copy.XXXXXX")
  cp -a "$WIN/$name" "$TMP/$name"
  mv "$TMP/$name" "$DEST/$name"
  rmdir "$TMP"
done
chmod +x "$UP/unixnu" "$UP/scripts/linux/setup-toolchain.py"
# Windows Git 的配置在 Linux 下不应继续生效
git -C "$UP" config core.symlinks true 2>/dev/null || true
git -C "$DEV" config core.symlinks true 2>/dev/null || true

log "4/6 复用已校验的 kernelcache 与 IPSW"
[ -f "$KC" ] || die "缺 $KC"
[ -f "$IPSW" ] || die "缺 $IPSW"
printf '%s  %s\n' "$KC_PIN" "$KC" | sha256sum -c - >/dev/null || die "kernelcache SHA-256 与 board pin 不符"
printf '  kernelcache OK (%s bytes, pin 匹配)\n' "$(stat -c%s "$KC")"
printf '  IPSW      OK (%s bytes, 经 /mnt/c 读取，不复制进 ext4)\n' "$(stat -c%s "$IPSW")"
mkdir -p "$DEV/.cache/ipsw/extract"
cp -n "$KC" "$DEV/.cache/ipsw/extract/kernelcache.decompressed" 2>/dev/null || true

log "5/6 Linux 工具链"
if [ "$SKIP" = 1 ]; then
  printf '  SKIP_TOOLCHAIN=1，跳过\n'
elif [ -x "$TOOLCHAIN/llvm/bin/clang" ]; then
  printf '  %s/llvm/bin/clang 已存在，跳过编译\n' "$TOOLCHAIN"
else
  printf '  首次安装会编译 LLVM，可能持续数小时；日志: %s\n' "$HOME/unixnu-toolchain.log"
  printf '  如提示密码，请输入 WSL 用户 %s 的 sudo 密码\n' "$(whoami)"
  sudo -v || die "sudo 不可用"
  (cd "$UP" && sudo -E env \
      HTTP_PROXY="$PROXY" HTTPS_PROXY="$PROXY" http_proxy="$PROXY" https_proxy="$PROXY" \
      GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=http.proxy GIT_CONFIG_VALUE_0="$PROXY" \
      GIT_CONFIG_KEY_1=https.proxy GIT_CONFIG_VALUE_1="$PROXY" \
      python3 scripts/linux/setup-toolchain.py "$TOOLCHAIN") 2>&1 | tee "$HOME/unixnu-toolchain.log"
fi
python3 "$UP/scripts/linux/setup-toolchain.py" --check || \
  printf '  (--check 未通过：若 /opt 工具链已生成，可稍后单独排查 host LLVM)\n'

log "6/6 defconfig 与状态"
cd "$UP"
export UNIXNU_DEVICE="$DEV" UNIXNU_TOOLCHAIN="$TOOLCHAIN" \
       UNIXNU_KERNELCACHE="$KC" UNIXNU_IPSW="$IPSW"
./unixnu defconfig gts7xlwifi_defconfig -D "$DEV"
./unixnu status --json -D "$DEV" || true

log "剩余输入检查"
show() { if [ "$2" = ok ]; then printf '  [OK]   %s\n' "$1"; else printf '  [MISS] %s\n' "$1"; fi; }
if [ -d "$DEV/.cache/firmware/root-policies" ] && \
   [ -n "$(ls -A "$DEV/.cache/firmware/root-policies" 2>/dev/null)" ]; then
  show ".cache/firmware/root-policies (board.toml:29)" ok
else
  show ".cache/firmware/root-policies (board.toml:29) - 需 owner 提供" miss
fi
if [ -f "$DEV/.cache/firmware/gpu/gpu.addon" ]; then
  show ".cache/firmware/gpu/gpu.addon (完整 addon, 含 Metal 插件)" ok
else
  show ".cache/firmware/gpu/gpu.addon - 目前只有 gpu-firmware.addon 片段, 必须合并" miss
fi
if [ -n "${UNIXNU_UEFI:-}" ] && [ -d "${UNIXNU_UEFI:-}" ]; then
  show "UNIXNU_UEFI (Renegade edk2 GCC5 树)" ok
else
  show "UNIXNU_UEFI (Renegade edk2 GCC5 树, 工作区无 firmware-t970)" miss
fi
show "trust cache / Data ramdisk seed / --unique-chip-id" miss
show "owner trust bundle (NativeAdrenoMetal + Turnip CDHashes)" miss
printf '\n  提示：GPU 固件片段绝不能直接改名为 gpu.addon，会丢掉 Metal 插件。\n'
printf '  合并：addon-add-dir.py full.addon gpu.addon --addon .cache/firmware/gpu/gpu-firmware.addon\n'

if [ "$RUN" = 1 ]; then
  log "RUN_BUILD=1，开始编译 kernel"
  ./unixnu build kernel -D "$DEV"
  ./unixnu build package -D "$DEV"
else
  printf '\n[setup] 环境已就绪。补齐上表 MISS 后编译：\n'
  printf '  cd %s\n' "$UP"
  printf '  export UNIXNU_DEVICE=%s UNIXNU_TOOLCHAIN=%s\n' "$DEV" "$TOOLCHAIN"
  printf '  export UNIXNU_KERNELCACHE=%s UNIXNU_IPSW=%s\n' "$KC" "$IPSW"
  printf '  ./unixnu build kernel  -D "$UNIXNU_DEVICE"\n'
  printf '  ./unixnu build package -D "$UNIXNU_DEVICE"\n'
  printf '  ./unixnu build firmware --uefi "$UNIXNU_UEFI" -D "$UNIXNU_DEVICE"\n'
  printf '  ./unixnu build payload --trust-cache <tc> --data-ramdisk <seed> --unique-chip-id <hex> -D "$UNIXNU_DEVICE"\n'
fi
printf '\n[setup] 完成。\n'
