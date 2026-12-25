import hashlib, os, re, shutil, subprocess
from pathlib import Path
E = Path('/mnt/e/SM-T970-flash')
work = Path('/home/over_agn/drv11l-work')
work.mkdir(exist_ok=True)
img = str(work / 'cache-payload.img')
shutil.copyfile(E / 'cache-payload-drivers11k.img', img)
def mt(a):
    r = subprocess.run(a, capture_output=True, text=True, env=dict(os.environ, MTOOLS_OVERWRITE='1'))
    assert r.returncode == 0, r.stderr
toml = work / 'unixnu.toml'
mt(['mcopy', '-i', img, '::/EFI/UniXNU/unixnu.toml', str(toml)])
t = toml.read_text(encoding='utf-8')
assert 'vsync=120' in t and ' t970-hz=120' in t
t = t.replace('vsync=120', 'vsync=60', 1).replace(' t970-hz=120', '', 1)
m = re.search(r'args = "([^"]*)"', t)
print('args len', len(m.group(1)))
toml.write_text(t, encoding='utf-8')
mt(['mdel', '-i', img, '::/EFI/UniXNU/unixnu.toml'])
mt(['mcopy', '-i', img, str(toml), '::/EFI/UniXNU/unixnu.toml'])
mt(['mcopy', '-i', img, '::/EFI/UniXNU/unixnu.toml', str(work / 'check.toml')])
assert 'vsync=60' in (work / 'check.toml').read_text(encoding='utf-8')
dst = E / 'cache-payload-drivers11l.img'
shutil.copyfile(img, dst)
sha = hashlib.sha256(dst.read_bytes()).hexdigest()
print('PACKED', dst, 'sha256=', sha)
fs = Path('/mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/.cache/flash-drv11-push.py').read_text()
Path('/mnt/c/Users/a1598/WorkBuddy/2026-12-05-23-58-05/.cache/flash-drv11l-push.py').write_text(fs.replace('drivers11', 'drivers11l'))
print('flash script written')
