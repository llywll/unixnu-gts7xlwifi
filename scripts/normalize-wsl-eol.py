#!/usr/bin/env python3
"""Make WSL build-copy worktrees match each git HEAD blob's line endings.

Windows-side checkouts are CRLF, but the repositories declare eol=lf, and
`git show HEAD:<file>` is authoritative: patch series and shell/python scripts
must be LF for `git apply` and shebangs, while EDK2 (mu_basecore) and some
test vectors are canonically CRLF. This script reconciles by HEAD, refreshes
the git index (stale stat cache shows spurious ` M`), and recurses into
nested submodules. Idempotent; safe to re-run.

Usage (inside WSL): python3 scripts/normalize-wsl-eol.py
"""
import pathlib
import shutil
import subprocess

HOME = pathlib.Path.home()
WSL = HOME / "unixnu"
MAIN = WSL / "UniXNU"
DEVICE = WSL / "UniXNU-gts7xlwifi"
FEEDS = MAIN / "out/feeds"
BACKUP = HOME / "unixnu-eol-backup"

KEEP_LF_SUFFIXES = {".patch", ".sh", ".py", ".pyi", ".pl"}
KEEP_LF_NAMES = {"availability", "ldid", "mig", "migcom"}


def must_stay_lf(rel: str) -> bool:
    p = pathlib.Path(rel)
    return p.suffix in KEEP_LF_SUFFIXES or p.name in KEEP_LF_NAMES


def head_blob(repo, rel):
    r = subprocess.run(["git", "-C", str(repo), "show", f"HEAD:{rel}"],
                       capture_output=True)
    return r.stdout if r.returncode == 0 else None


def reconcile(repo, label, backup_root=None):
    status = subprocess.check_output(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"]
    ).decode(errors="replace")
    modified = [l[3:] for l in status.splitlines()
                if l[:2] == " M" and (repo / l[3:]).is_file()]
    fixed = 0
    for rel in modified:
        work = (repo / rel).read_bytes()
        hb = head_blob(repo, rel)
        if hb is None or hb == work:
            continue
        if b"\r\n" not in hb and b"\r\n" in work:
            (repo / rel).write_bytes(work.replace(b"\r\n", b"\n"))
            fixed += 1
        elif b"\r\n" in hb and b"\r\n" not in work:
            if must_stay_lf(rel):
                continue  # patches/scripts intentionally stay LF
            bfile = (backup_root / rel) if backup_root else None
            if bfile and bfile.is_file() and b"\r\n" in bfile.read_bytes():
                shutil.copy2(bfile, repo / rel)
            else:
                (repo / rel).write_bytes(work.replace(b"\n", b"\r\n"))
            fixed += 1
    verified = [rel for rel in modified
                if head_blob(repo, rel) == (repo / rel).read_bytes()]
    if verified:
        subprocess.run(["git", "-C", str(repo), "add", "-u", "--", *verified], check=True)
    after = subprocess.check_output(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"]
    ).decode(errors="replace")
    return fixed, len(after.splitlines())


def normalize_tree(root, label):
    """Normalize CRLF in build-chain inputs of a non-feed checkout."""
    BINARY = {".bin", ".a", ".o", ".so", ".dylib", ".efi", ".dtb", ".png",
              ".jpg", ".jpeg", ".gif", ".mbn", ".tlv", ".elf", ".fw",
              ".ipsw", ".dmg", ".zip", ".gz", ".xz", ".tar", ".vhdx",
              ".ico", ".pdf", ".woff", ".woff2", ".ttf", ".otf", ".nib",
              ".car", ".addon", ".bpl", ".ko"}
    SKIP = {".git", "__pycache__", "node_modules"}
    n = 0
    for p in root.rglob("*"):
        if not p.is_file() or p.is_symlink() or set(p.parts) & SKIP:
            continue
        if p.suffix.lower() in BINARY:
            continue
        b = p.read_bytes()
        if b"\r\n" not in b or b"\x00" in b[:8192]:
            continue
        p.write_bytes(b.replace(b"\r\n", b"\n"))
        n += 1
    print(f"  {label:<30} normalized {n} files to LF")
    return n


print("== main / device checkouts ==")
normalize_tree(MAIN / "patches", "UniXNU/patches")
normalize_tree(MAIN / "scripts", "UniXNU/scripts")
normalize_tree(MAIN / "kits", "UniXNU/kits")
normalize_tree(DEVICE / "patches", "device/patches")
normalize_tree(DEVICE / "scripts", "device/scripts")
normalize_tree(DEVICE / "configs", "device/configs")
normalize_tree(DEVICE / "dts", "device/dts")

print("== feed repositories (HEAD-driven) ==")
for repo in sorted(p for p in FEEDS.iterdir() if (p / ".git").exists()):
    fixed, dirty = reconcile(repo, repo.name, BACKUP / "UniXNU/out/feeds" / repo.name)
    print(f"  {repo.name:<38} fixed={fixed:<5} dirty={dirty}")
    if (repo / ".gitmodules").exists():
        subs = subprocess.check_output(
            ["git", "-C", str(repo), "submodule", "foreach", "--quiet", "echo $displaypath"],
            text=True, stderr=subprocess.DEVNULL,
        ).splitlines()
        for rel in subs:
            sub = repo / rel
            if (sub / ".git").exists():
                f, d = reconcile(sub, f"{repo.name}/{rel}")
                if d:
                    print(f"    submodule {rel:<48} dirty={d}")
print("done")
