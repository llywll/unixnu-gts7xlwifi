import hashlib, json, os, shutil, struct, subprocess, sys, tempfile
from pathlib import Path
from types import SimpleNamespace

U = Path('/home/over_agn/unixnu/UniXNU')
B = U / 'out/gts7xlwifi/ipados-17.7.11-21H461/gts7xlwifi'
TREE = B / 'tree'
WB = Path('/home/over_agn/unixnu/UniXNU-gts7xlwifi')
PKG = WB / 'package'
E = Path('/mnt/e/SM-T970-flash')
SVC = Path('/home/over_agn/svc-out')
WORK = Path('/home/over_agn/drv11k-work')
WORK.mkdir(parents=True, exist_ok=True)

print('=== drivers11k: PMIC PON SHUTDOWN + PS_HOLD for iPad slide-to-power-off + power-hold chord + opt-in 120Hz (on top of 11j) ===', flush=True)

# Step 0: reuse the 11h objects (Pogo/BacklightProbe/Bluetooth) and 11h addon/trustcache unchanged
for n in ('T970Pogo.late.o', 'T970Bluetooth.o'):
    src = Path('/home/over_agn/drv11h-work') / n
    assert src.is_file(), src
    shutil.copyfile(src, WORK / n)
shutil.copyfile('/home/over_agn/drv11j-work/ButtonProbe.o', WORK / 'ButtonProbe.o')
new_addon = SVC / 'gpu-wifi-bt5-drv11h.addon'
new_tc = SVC / 'trust-drivers11h.bin'
assert new_addon.is_file() and new_tc.is_file()
addon_b = new_addon.read_bytes()
tcb = new_tc.read_bytes()
print('reused 11h objects/addon/trustcache; addon', len(addon_b), 'trust', len(tcb), flush=True)

r = subprocess.run([sys.executable, '/mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/.cache/compile-drv11k.py'], capture_output=True, text=True, timeout=300)
assert r.returncode == 0, 'ButtonProbe compile failed: ' + (r.stdout + r.stderr)[-3000:]
print(r.stdout.strip(), flush=True)
record = json.loads((TREE / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json')
                    .read_text().strip().rstrip(','))
OUT = TREE / 'build/native-legacy-display'

# Step 5: archive (same nine replacements as 11h, archive reset to the pre-drivers backup first)
ar = OUT / 'libNativeLegacyDisplay.late.a'
ar_bak = Path('/home/over_agn/drv11-backups/libNativeLegacyDisplay.late.a.drv9-37')
assert ar_bak.exists()
shutil.copyfile(ar_bak, ar)
drv11_objs = Path('/home/over_agn/drv11-build/objs')
repl_names = ['HidInputProbe.o', 'ButtonProbe.o', 'T970Adsp.o', 'T970Audio.o', 'T970Sensors.o', 'T970Haptics.late.o']
stage_ar = WORK / 'ar'
shutil.rmtree(stage_ar, ignore_errors=True)
stage_ar.mkdir()
for n in repl_names:
    shutil.copyfile(drv11_objs / n, stage_ar / n)
shutil.copyfile(WORK / 'ButtonProbe.o', stage_ar / 'ButtonProbe.o')
for n in ('T970Pogo.late.o', 'BacklightProbe.o', 'T970Bluetooth.o'):
    shutil.copyfile(WORK / n, stage_ar / n)
add_list = repl_names + ['T970Pogo.late.o', 'BacklightProbe.o', 'T970Bluetooth.o']
r = subprocess.run(['llvm-ar', 'r', str(ar)] + [str(stage_ar / n) for n in add_list],
                   capture_output=True, text=True, timeout=60)
assert r.returncode == 0, r.stderr
members = subprocess.run(['llvm-ar', 't', str(ar)], capture_output=True, text=True, check=True).stdout.split()
assert len(members) == 38, len(members)
rep_p = ar.with_name('build-report.json')
rep = json.loads(rep_p.read_text())
rep['archive_sha256'] = hashlib.sha256(ar.read_bytes()).hexdigest()
rep_p.write_text(json.dumps(rep, indent=2) + '\n')
print('archive rebuilt OK (38 members)', flush=True)

# Step 6: env & LinkStubs / BootProgress / relink
sys.path.insert(0, str(TREE / 'scripts'))
from unixnu import config as uconfig, kernel as uk
ctx = SimpleNamespace()
ctx.schema_version = 2
ctx.tree = TREE
cfg = uconfig.parse_config((B / '.config').read_text())
ctx.need_config = lambda: cfg
profile_dir = U / 'profiles/os/ipados-17.7.11-21H461'
arch_dirs = list((U / 'profiles/arch').glob('*/profile.toml'))
arch_profile_dir = arch_dirs[0].parent if arch_dirs else U / 'profiles/arch'
ctx.profile_roots = {'os': profile_dir, 'arch': arch_profile_dir}
board_t = uconfig.load_toml(WB / 'board.toml')
prof_t = uconfig.load_toml(profile_dir / 'profile.toml')
board_m = dict(board_t)
board_m['os'] = prof_t.get('os', {})
board_m['ipsw'] = prof_t.get('ipsw', board_t.get('ipsw', {}))
board_m['root'] = prof_t.get('root', board_t.get('root', {}))
ctx.board = board_m

env = dict(os.environ, ZERO_AR_DATE='1')
env.update(uk.linux_env(ctx))
env.update(uk.xnu_env(ctx))
env.update(uk.version_env({}, ctx))
env['UNIXNU_UEFI'] = '/home/over_agn/unixnu/uefi-gts7xlwifi'
env['UNIXNU_PATCH_LIST'] = '/tmp/unixnu-skip-repatch.list'
env['JOBS'] = str(min(os.cpu_count() or 8, 16))

ls_c = TREE / 'kits/gts7xlwifi/LinkStubs.c'
ls_txt = ls_c.read_text().replace('\r\n', '\n')
old_weak = '''T970_WEAK const uint8_t t970_gpu_addon_data[8];
T970_WEAK const uint64_t t970_gpu_addon_size = 0;'''
if old_weak in ls_txt:
    ls_txt = ls_txt.replace(old_weak, '// strong T970GpuAddon.o provides addon', 1)
ls_work = WORK / 'ls'
ls_work.mkdir(exist_ok=True)
clean_ls_c = ls_work / 'LinkStubs.c'
clean_ls_c.write_text(ls_txt)
ls_build = TREE / 'build/link-stubs'
bak_a = ls_build / 'libLinkStubs.a.bak-ngpu'
archive = ls_build / 'libLinkStubs.a'
legacy_disp = env.get('XNU_NATIVE_LEGACY_DISPLAY', '1')
run_ls = subprocess.run(
    ['clang', '-target', 'arm64-apple-ios17.0', '-mkernel', '-ffreestanding',
     '-DXNU_NATIVE_LEGACY_DISPLAY=%s' % legacy_disp, '-Os', '-Wall', '-Werror',
     '-c', str(clean_ls_c), '-o', str(ls_work / 'LinkStubs.o')],
    capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, env=env)
assert run_ls.returncode == 0, run_ls.stderr[-1500:]
addon_o = ls_work / 'T970GpuAddon.o'
r_s = subprocess.run(
    ['clang', '-target', 'arm64-apple-ios17.0', '-mkernel', '-c',
     '-DT970_GPU_ADDON="%s"' % str(new_addon), str(WB / 'package/T970GpuAddon.S'), '-o', str(addon_o)],
    capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, env=env)
assert r_s.returncode == 0, r_s.stderr[-1500:]
merged_o = ls_work / 'LinkStubs.merged.o'
r_m = subprocess.run(['xcrun', 'ld', '-r', '-arch', 'arm64', str(ls_work / 'LinkStubs.o'), str(addon_o), '-o', str(merged_o)],
                     capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, env=env)
assert r_m.returncode == 0 and merged_o.exists(), r_m.stderr[-1500:]
orig_ls_members = subprocess.run(['llvm-ar', 't', str(bak_a)], capture_output=True, text=True, check=True).stdout.split()
ls_objs_dir = ls_work / 'orig-objs'
shutil.rmtree(ls_objs_dir, ignore_errors=True)
ls_objs_dir.mkdir()
shutil.copyfile(merged_o, ls_work / 'LinkStubs.o')
new_list = []
for m in orig_ls_members:
    if m == 'LinkStubs.o':
        new_list.append(str(ls_work / 'LinkStubs.o'))
    else:
        subprocess.run(['llvm-ar', 'x', str(bak_a), m], cwd=str(ls_objs_dir), check=True)
        new_list.append(str(ls_objs_dir / m))
archive.unlink(missing_ok=True)
subprocess.run(['llvm-ar', 'rcs', str(archive)] + new_list, env=env, check=True)

r = subprocess.run(['python3', 'scripts/build-platform-power.py'], cwd=str(TREE), env=env, capture_output=True, text=True, timeout=240)
assert r.returncode == 0, 'platform-power failed: ' + (r.stderr + r.stdout)[-5000:]
print('ShengPlatformPower rebuilt:', r.stdout.strip().splitlines()[-1], flush=True)

r = subprocess.run(['python3', 'scripts/build-boot-progress.py'], cwd=str(TREE), env=env, capture_output=True, text=True, timeout=240)
assert r.returncode == 0, 'build-boot-progress failed: ' + (r.stderr + r.stdout)[-5000:]
print('libBootProgress.a rebuilt OK', flush=True)

log_path = E / 'relink-kernel-drivers11k.log'
with open(log_path, 'wb') as lf:
    r = subprocess.run(['bash', 'scripts/build-xnu-4k-baseline.sh'], cwd=str(TREE), env=env, stdout=lf, stderr=subprocess.STDOUT, timeout=1800)
assert r.returncode == 0, 'baseline failed:\n' + log_path.read_bytes()[-8000:].decode('utf-8', 'replace')
print('baseline.sh relink OK', flush=True)

KU = TREE / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/mach.development.bcm2837.unstripped'
ku = KU.read_bytes()
for needle in (b'boot_reset_pon_shutdown', b'SHUTDOWN set', b'T970PlatformPower: %s rc=%d', b'PS_HOLD map refused', b't970-power-hold', b'ch=%u tap=%u', b't970-hz', b'hz=%u dcs=%d'):
    assert needle in ku, f'missing {needle} in kernel'
assert b'CLEANPSHOLD' not in ku and b'AUTO-HANDOFF' not in ku

pspec = dict(prof_t['kernel']['prelink'])
pspec.update(board_t.get('kernel', {}).get('prelink', {}))
kernel_bin = TREE / pspec['kernel']
cache_bin = U / 'out/ipsw/21H461/kernelcache.decompressed'
cmd = ['python3', str(TREE / pspec['tool']), '--kernel', str(kernel_bin), '--prelinked', str(cache_bin),
       '--slide=%s' % pspec.get('slide', '0')]
for root in pspec.get('roots', []):
    cmd += ['--root', root]
if pspec.get('early_security_init'):
    cmd += ['--early-security-init', pspec['early_security_init']]
cmd += pspec.get('extra_args', [])
cand = E / 'kernel-macho-drivers11k.macho'
if cand.exists():
    cand.unlink()
r = subprocess.run(cmd + ['--output', str(cand)], cwd=str(TREE), capture_output=True, text=True, timeout=600)
assert r.returncode == 0 and cand.is_file(), 'prelink failed: ' + r.stderr[-1500:]
cand_b = cand.read_bytes()
assert b'boot_reset_pon_shutdown' in cand_b
print('prelink OK', len(cand_b), flush=True)

# Step 7: pack FAT from 11h image replacing kernel.macho only
wdir = WORK / 'pack'
shutil.rmtree(wdir, ignore_errors=True)
wdir.mkdir(parents=True)
img = str(wdir / 'cache-payload.img')
base_img = str(E / 'cache-payload-drivers11j.img')
shutil.copyfile(base_img, img)

def mt(args):
    rr = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180,
                        env=dict(os.environ, MTOOLS_OVERWRITE='1'))
    assert rr.returncode == 0, 'mtools fail %s: %s' % (args, rr.stderr)

mt(['mdel', '-i', img, '::/EFI/UniXNU/Payloads/kernel.macho'])
mt(['mcopy', '-i', img, str(cand), '::/EFI/UniXNU/Payloads/kernel.macho'])

for name in ('unixnu.toml', 'kernel.macho.adt', 'kernel.macho.gpuaddon', 'kernel.macho.trustcache', 'kernel.macho'):
    p_back = wdir / ('back-' + name)
    src_dir = '::/EFI/UniXNU/' if name == 'unixnu.toml' else '::/EFI/UniXNU/Payloads/'
    mt(['mcopy', '-i', img, src_dir + name, str(p_back)])
    if name == 'kernel.macho':
        assert p_back.read_bytes() == cand_b
    else:
        p_orig = wdir / ('orig-' + name)
        mt(['mcopy', '-i', base_img, src_dir + name, str(p_orig)])
        assert p_back.read_bytes() == p_orig.read_bytes(), f'{name} changed unexpectedly!'

# 120Hz opt-in: vsync=120 and t970-hz=120 in the payload's unixnu.toml (args 996 -> 1009 bytes, limit 1023)
import re as _re
_toml = wdir / 'unixnu.toml'
mt(['mcopy', '-i', img, '::/EFI/UniXNU/unixnu.toml', str(_toml)])
_tt = _toml.read_text(encoding='utf-8')
assert 'vsync=60' in _tt and 't970-hz=' not in _tt
_tt = _tt.replace('vsync=60', 'vsync=120', 1)
_m = _re.search(r'args = "([^"]*)"', _tt)
assert _m, 'args line missing'
_newargs = _m.group(1) + ' t970-hz=120'
assert len(_newargs) <= 1023, len(_newargs)
_tt = _tt.replace(_m.group(1), _newargs, 1)
_toml.write_text(_tt, encoding='utf-8')
mt(['mdel', '-i', img, '::/EFI/UniXNU/unixnu.toml'])
mt(['mcopy', '-i', img, str(_toml), '::/EFI/UniXNU/unixnu.toml'])
print('unixnu.toml: vsync=120 t970-hz=120 args len', len(_newargs), flush=True)

dst = E / 'cache-payload-drivers11k.img'
shutil.copyfile(img, dst)
sha = hashlib.sha256(dst.read_bytes()).hexdigest()
print('PACKED', dst, 'sha256=', sha, flush=True)

fs_src = Path('/mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/.cache/flash-drv11-push.py').read_text()
Path('/mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/.cache/flash-drv11k-push.py').write_text(
    fs_src.replace('drivers11', 'drivers11k'))
print('=== DRIVERS11I BUILD SUCCESS === sha256=' + sha, flush=True)
