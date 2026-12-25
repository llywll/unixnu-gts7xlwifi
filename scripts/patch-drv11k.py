#!/usr/bin/env python3
from pathlib import Path

p = Path('/home/over_agn/unixnu/UniXNU-gts7xlwifi/package/BacklightProbe.cpp')
t = p.read_text(encoding='utf-8').replace('\r\n', '\n')
assert 't970_dpu_set_line_rate' not in t

def rep(a, b):
    global t
    assert t.count(a) == 1, (t.count(a), a[:60])
    t = t.replace(a, b, 1)

rep("unsigned gUsable = 0;      // links whose first packet completed (only those carry the level)\n",
    "unsigned gUsable = 0;      // links whose first packet completed (only those carry the level)\n"
    "unsigned gHz = 0;          // t970-hz=120 (opt-in): panel frequency register 0x60 0x20 + DPU tear-check line count\n")

rep('    PE_parse_boot_argn("t970-bl-dsi", &gLinks, sizeof gLinks);\n    if (!(gLinks & 3)) gLinks = 3;\n',
    '    PE_parse_boot_argn("t970-bl-dsi", &gLinks, sizeof gLinks);\n    if (!(gLinks & 3)) gLinks = 3;\n'
    '    PE_parse_boot_argn("t970-hz", &gHz, sizeof gHz);\n'
    '    if (gHz != 60 && gHz != 120) gHz = 0;\n')

rep("    native_backlight_stats[0] = 2;\n    if (gMode == 2) return;\n",
    "    native_backlight_stats[0] = 2;\n"
    "    // t970-hz=120/60: switch the panel's frequency register (DCS 0x60: 0x20 = 120 Hz, 0x00 = 60 Hz, S6TUUM3; same\n"
    "    // DSI link rate and DSC mode in both) and set the DPU tear-check line count for that rate after 50 ms.\n"
    "    if (gHz == 60 || gHz == 120) {\n"
    "        const uint8_t cmd[2] = {0x60, (uint8_t)(gHz == 120 ? 0x20 : 0x00)};\n"
    "        IOLockLock(gLock);\n"
    "        const int rc = longWrite(cmd, sizeof cmd);\n"
    "        IOLockUnlock(gLock);\n"
    "        IOSleep(50);\n"
    "        if (!rc) t970_dpu_set_line_rate(gHz);\n"
    "        t970_120hz_diag[0] = gHz;\n"
    "        t970_120hz_diag[1] = (uint32_t)rc;\n"
    "    }\n"
    "    if (gMode == 2) return;\n")

rep("extern \"C\" {volatile uint32_t native_t970_dpu[5]; volatile uint32_t t970_intf2_ar[2];}\n",
    "extern \"C\" {volatile uint32_t native_t970_dpu[5]; volatile uint32_t t970_intf2_ar[2];}\n"
    "extern \"C\" volatile uint32_t t970_120hz_diag[2];   // [0] t970-hz asked, [1] frequency DCS answer (0 = sent)\n")

rep("namespace {\nunsigned gMode;\n",
    "extern \"C\" void t970_dpu_set_line_rate(unsigned hz);\n"
    "extern \"C\" volatile uint32_t t970_120hz_diag[2];\n"
    "\nnamespace {\nunsigned gMode;\n")

rep("// Called by the GPU presenter right before it hands a frame to the copy:",
    "// INTF1/INTF2 tear-check line count for the panel rate: SYNC_CONFIG_VSYNC (0x288) low 19 bits (bit 19 count mode, bit 20\n"
    "// restart at TE kept). vsync clock 19.2 MHz / (vtotal 1752+48+64+48 = 1912 x Hz): 167 at 60 Hz, 83 at 120 Hz.\n"
    "extern \"C\" void t970_dpu_set_line_rate(unsigned hz)\n"
    "{\n"
    "    if (!gMdp) return;\n"
    "    const unsigned lines = 19200000u / (1912u * (hz ? hz : 60u));\n"
    "    for (unsigned i = 1; i <= 2; ++i) {\n"
    "        volatile uint32_t *reg = &gMdp[(0x6b000 + 0x800 * i + 0x288) / 4];\n"
    "        const uint32_t before = *reg;\n"
    "        if ((before & (1u << 19)) && (before & 0x7ffffu)) *reg = (before & ~0x7ffffu) | lines;\n"
    "    }\n"
    "    __asm__ volatile(\"dsb sy\" ::: \"memory\");\n"
    "}\n"
    "// Called by the GPU presenter right before it hands a frame to the copy:")

rep('    int at = snprintf(row, cap, "[dpu] ar %x>%x waits %u late %u us %u |", native_t970_dpu[0], native_t970_dpu[1], native_t970_dpu[2],\n'
    '                      native_t970_dpu[3], native_t970_dpu[4]);',
    '    int at = snprintf(row, cap, "[dpu] ar %x>%x waits %u late %u us %u hz=%u dcs=%d |", native_t970_dpu[0], native_t970_dpu[1],\n'
    '                      native_t970_dpu[2], native_t970_dpu[3], native_t970_dpu[4], t970_120hz_diag[0], (int)t970_120hz_diag[1]);')

p.write_text(t, encoding='utf-8')
print('BacklightProbe.cpp patched for opt-in 120Hz')
