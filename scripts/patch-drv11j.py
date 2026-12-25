#!/usr/bin/env python3
from pathlib import Path

PKG = Path('/home/over_agn/unixnu/UniXNU-gts7xlwifi/package')

bp = PKG / 'ButtonProbe.cpp'
t = bp.read_text(encoding='utf-8').replace('\r\n', '\n')
assert 'powerHoldStep' not in t, 'already patched'

a = "#include <kern/thread.h>\n"
assert t.count(a) == 1
t = t.replace(a, a + "#include <kern/clock.h>\n", 1)

helper = '''// Power long-press -> Power+VolumeUp shutdown chord (TB-J716F verified behaviour on iPadOS 17.7.11 21H461,
// home-button-type=2): SpringBoard treats a single held Power as a (here disabled) Siri request and never opens
// Slide to Power Off; Power+VolumeUp is the shutdown chord. A single held Power is withheld 450 ms, then reported
// as Power|VolumeUp for at least 1700 ms. A short tap becomes a clean 150 ms Power pulse (lock/wake). Physical
// chords and the volume keys pass through at once. Time-based because this thread also wakes on interrupts.
struct PowerHold {unsigned state; uint64_t since;};
static uint64_t nowMs() {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000000u;
}
static uint32_t powerHoldStep(PowerHold *s, uint32_t phys, uint64_t now, bool enabled) {
    if (!enabled) {s->state = 0; return phys;}
    switch (s->state) {
        case 0:   // idle
            if (phys == BT_REPORT_POWER) {s->state = 1; s->since = now; return 0;}
            return phys;
        case 1:   // pending: single Power held, undecided
            if (phys == 0) {
                s->state = 2; s->since = now;
                t970_btn_keys[6] = t970_btn_keys[6] + 1;
                return BT_REPORT_POWER;
            }
            if (phys != BT_REPORT_POWER) {s->state = 0; return phys;}
            if (now - s->since >= 450) {
                s->state = 3; s->since = now;
                t970_btn_keys[5] = t970_btn_keys[5] + 1;
                return BT_REPORT_POWER | BT_REPORT_VOLUME_UP;
            }
            return 0;
        case 2:   // tap pulse: hold Power for 150 ms
            if (phys & ~BT_REPORT_POWER) {s->state = 0; return phys;}
            if (now - s->since >= 150) {s->state = 0; return 0;}
            return BT_REPORT_POWER;
        case 3:   // chord: hold Power|VolumeUp at least 1700 ms, then while Power stays down
            if (now - s->since < 1700 || (phys & BT_REPORT_POWER))
                return BT_REPORT_POWER | BT_REPORT_VOLUME_UP | (phys & BT_REPORT_VOLUME_DOWN);
            s->state = 0;
            return phys;
    }
    s->state = 0;
    return phys;
}

'''
anchor = "void buttonsThread(void *, wait_result_t) {"
assert t.count(anchor) == 1
t = t.replace(anchor, helper + anchor, 1)

old_head = '''    uint32_t seen = gEvents, last = 0, lastSent = 0;
    bool chordPrev = false;
    for (;;) {'''
new_head = '''    uint32_t seen = gEvents, last = 0, lastSent = 0;
    bool chordPrev = false;
    unsigned powerHold = 1;
    (void)PE_parse_boot_argn("t970-power-hold", &powerHold, sizeof powerHold);
    PowerHold hold = {0, 0};
    for (;;) {'''
assert t.count(old_head) == 1
t = t.replace(old_head, new_head, 1)

old_body = '''        uint32_t outMask = mask;
        if ((mask & 0xau) == 0xau) {
            outMask = mask & ~2u;
            if (!chordPrev) { t970_btn_keys[3] = t970_btn_keys[3] + 1; chordPrev = true; }
        } else {
            chordPrev = false;
        }
        t970_btn_keys[4] = (uint32_t)outMask;'''
new_body = '''        uint32_t phys = mask;
        if ((mask & 0xau) == 0xau) {
            phys = mask & ~2u;
            if (!chordPrev) { t970_btn_keys[3] = t970_btn_keys[3] + 1; chordPrev = true; }
        } else {
            chordPrev = false;
        }
        const uint32_t outMask = powerHoldStep(&hold, phys, nowMs(), powerHold != 0);
        t970_btn_keys[4] = (uint32_t)outMask;'''
assert t.count(old_body) == 1
t = t.replace(old_body, new_body, 1)
bp.write_text(t, encoding='utf-8')
print('ButtonProbe.cpp patched')

bg = PKG / 'BootProgress.c'
g = bg.read_text(encoding='utf-8').replace('\r\n', '\n')
old_key = '''        bn = snprintf(b3buf, sizeof b3buf, "BTNKEY p=%u u=%u d=%u cblk=%u last=%u\\n",
                      t970_btn_keys[0], t970_btn_keys[1], t970_btn_keys[2], t970_btn_keys[3], t970_btn_keys[4]);'''
new_key = '''        bn = snprintf(b3buf, sizeof b3buf, "BTNKEY p=%u u=%u d=%u cblk=%u last=%u ch=%u tap=%u\\n",
                      t970_btn_keys[0], t970_btn_keys[1], t970_btn_keys[2], t970_btn_keys[3], t970_btn_keys[4],
                      t970_btn_keys[5], t970_btn_keys[6]);'''
if old_key in g:
    g = g.replace(old_key, new_key, 1)
    bg.write_text(g, encoding='utf-8')
    print('BootProgress.c BTNKEY extended')
else:
    print('BootProgress.c BTNKEY already extended' if 'ch=%u tap=%u' in g else 'BootProgress anchor MISSING')
