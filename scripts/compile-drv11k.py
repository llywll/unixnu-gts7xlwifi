import json, shutil, subprocess, tempfile
from pathlib import Path

TREE = Path('/home/over_agn/unixnu/UniXNU/out/gts7xlwifi/ipados-17.7.11-21H461/gts7xlwifi/tree')
PKG = Path('/home/over_agn/unixnu/UniXNU-gts7xlwifi/package')
WORK = Path('/home/over_agn/drv11k-work')
WORK.mkdir(parents=True, exist_ok=True)
rec = json.loads((TREE / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))
args = rec['arguments']
OUT = TREE / 'build/native-legacy-display'
stage = Path(tempfile.mkdtemp(prefix='drv11k-cpp-', dir='/home/over_agn'))
src = stage / 'BacklightProbe.cpp'
shutil.copyfile(PKG / 'BacklightProbe.cpp', src)
cmd, supp, i = [], [], 0
while i < len(args):
    v = args[i]
    if v == rec['file']:
        cmd.append(str(src))
    elif v == '-o':
        cmd += ['-o', str(WORK / 'BacklightProbe.o')]
        i += 1
    elif v == '-Xclang' and args[i + 1].startswith('-W'):
        i += 1
    elif v.startswith('-Wno-'):
        supp.append(v)
    elif not v.startswith(('-W', '-DXNU_BOOT_PROGRESS=')):
        cmd.append(v)
    i += 1
cmd += ['-mgeneral-regs-only', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
        '-Wno-c99-designator', '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion',
        '-Wno-missing-designated-field-initializers',
        '-I', str(rec['directory']), '-I', str(TREE / '.cache/xnu-work/osfmk'), '-I', str(OUT),
        '-I', str(PKG), '-I', str(TREE / 'build/sheng-hid-input')] + supp
r = subprocess.run(cmd, cwd=rec['directory'], capture_output=True, text=True, timeout=240)
shutil.rmtree(stage, ignore_errors=True)
if r.returncode != 0:
    print(r.stderr[-5000:])
    raise SystemExit(1)
print('BacklightProbe.o compiled OK', (WORK / 'BacklightProbe.o').stat().st_size)
