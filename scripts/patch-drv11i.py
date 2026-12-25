#!/usr/bin/env python3
"""drivers11i: real PMIC shutdown for the iPad slide-to-power-off path.

ShengPlatformPower's halt branch only sent PSCI SYSTEM_OFF, which this firmware does not implement
(returns at once); XNU then panics, the APSS watchdog bites and XBL takes the abnormal reset to EDL 9008.
Fix: configure the PM8150 PON for PON_POWER_OFF_SHUTDOWN over SPMI (vendor qpnp_pon_reset_config flow),
verify by read-back, then release PS_HOLD (0x0c264000 = 0). PMIC cuts power completely instead of resetting.
"""
from pathlib import Path

WB = Path('/home/over_agn/unixnu/UniXNU-gts7xlwifi')
PKG = WB / 'package'


def norm(p):
    return p.read_text(encoding='utf-8').replace('\r\n', '\n')


# ---------------- BootReset.c: PON shutdown + busy-wait SPMI polls ----------------
br = PKG / 'BootReset.c'
t = norm(br)
assert 'boot_reset_pon_shutdown' not in t, 'BootReset.c already patched?'

old_enum = "enum {PonSubtype = 0x805, PonSpare = 0x88f, PonGen2Subtype = 0x04, PonReasonBootloader = 0x02};"
new_enum = old_enum + """
// PM8150 PON PS_HOLD reset control (vendor qpnp-power-on.h, qcom,power-on@800 = PPID 8 on SID 0).
// PON_POWER_OFF_SHUTDOWN (4) makes a PS_HOLD release shut the PMIC down completely instead of resetting.
enum {PonRevision2 = 0x801, PonPsHoldRstCtl = 0x85a, PonPsHoldRstCtl2 = 0x85b};
enum {PonResetEn = 0x80, PonPowerOffMask = 0x0f, PonPowerOffShutdown = 0x04};"""
assert t.count(old_enum) == 1
t = t.replace(old_enum, new_enum, 1)

old_poll = "enum {SpmiOpExtWritel = 0, SpmiStatusDone = 1, SpmiStatusErr = 0x0e, SpmiPollLimit = 1000};"
new_poll = ("enum {SpmiOpExtWritel = 0, SpmiStatusDone = 1, SpmiStatusErr = 0x0e, SpmiPollLimit = 50000};   // 1 us busy steps, <= 50 ms")
assert t.count(old_poll) == 1
t = t.replace(old_poll, new_poll, 1)

assert t.count("    IOSleep(1);\n") == 2, t.count("    IOSleep(1);\n")
t = t.replace("    IOSleep(1);\n", "    IODelay(1);\n")

shutdown_fn = r'''
// Configures the system-reset PON (PM8150 @800, PPID 8, SID 0) for PON_POWER_OFF_SHUTDOWN exactly as the vendor
// kernel's qpnp_pon_reset_config does before it releases PS_HOLD: clear PON_RESET_EN, wait, select the power-off
// type in PON_PS_HOLD_RST_CTL, set PON_RESET_EN again. Default is a reset; on this tablet a reset issued from XNU
// reaches XBL as an abnormal reset and lands in EDL 9008, while SHUTDOWN cuts the PMIC off without XBL running.
// 0 = configured and read back. text carries the register trace for the log.
int boot_reset_pon_shutdown(char *text, unsigned cap) {
  if (pon_ready(text, cap)) return 1;
  IOLockLock(pon_lock);
  uint8_t rev2 = 0, en_before = 0, en_cleared = 0, ctl_before = 0, ctl_after = 0, en_after = 0;
  int rc = pon_read(PonRevision2, &rev2);
  if (rc) {
    snprintf(text, cap, "pon shutdown: rev2 read rc=%d", rc);
    IOLockUnlock(pon_lock);
    return rc;
  }
  const unsigned rst_en = rev2 == 0 ? PonPsHoldRstCtl : PonPsHoldRstCtl2;   // vendor: revision 0 keeps the enable in CTL
  rc = pon_read(rst_en, &en_before);
  if (!rc) rc = pon_write(rst_en, (uint8_t)(en_before & (uint8_t)~PonResetEn));
  IODelay(1000);   // vendor: udelay(500), >= 10 sleep clock cycles between the two enable writes
  if (!rc) rc = pon_read(rst_en, &en_cleared);
  if (!rc) rc = pon_read(PonPsHoldRstCtl, &ctl_before);
  if (!rc) rc = pon_write(PonPsHoldRstCtl, (uint8_t)((ctl_before & (uint8_t)~PonPowerOffMask) | PonPowerOffShutdown));
  if (!rc) rc = pon_read(PonPsHoldRstCtl, &ctl_after);
  if (!rc) rc = pon_write(rst_en, (uint8_t)(en_cleared | PonResetEn));
  if (!rc) rc = pon_read(rst_en, &en_after);
  const int ok = !rc && (ctl_after & PonPowerOffMask) == PonPowerOffShutdown && (en_after & PonResetEn) == PonResetEn;
  if (!ok) (void)pon_write(rst_en, (uint8_t)(en_cleared | PonResetEn));   // do not leave the reset path disabled
  snprintf(text, cap, "pon%03x rev2 %02x ctl %02x->%02x en %02x->%02x->%02x rc=%d %s",
           rst_en, rev2, ctl_before, ctl_after, en_before, en_cleared, en_after, rc, ok ? "SHUTDOWN set" : "FAILED");
  IOLockUnlock(pon_lock);
  return ok ? 0 : 9;
}

'''
anchor = "// The APSS watchdog (qcom,wdt@17c10000"
assert t.count(anchor) == 1
t = t.replace(anchor, shutdown_fn + anchor, 1)
br.write_text(t, encoding='utf-8')
print('BootReset.c: boot_reset_pon_shutdown added')

# ---------------- ShengPlatformPower.cpp: halt uses PON shutdown + PS_HOLD release ----------------
sp = PKG / 'ShengPlatformPower.cpp'
t = norm(sp)
assert 'boot_reset_pon_shutdown' not in t, 'ShengPlatformPower.cpp already patched?'

old_ext = '''extern "C" int (*PE_halt_restart)(unsigned int);
extern "C" volatile uint64_t t970_halt_restart_seen[2];'''
new_ext = '''extern "C" int (*PE_halt_restart)(unsigned int);
extern "C" int boot_reset_pon_shutdown(char *text, unsigned cap);
extern vm_offset_t ml_io_map_unmappable(vm_offset_t phys_addr, vm_size_t size, uint32_t flags);
extern "C" volatile uint64_t t970_halt_restart_seen[2];'''
assert t.count(old_ext) == 1
t = t.replace(old_ext, new_ext, 1)

old_fn = '''static int t970_halt_restart(unsigned type)
{
  uint64_t function;
  switch (type) {
    case kPEHaltCPU:
    case kPEUPSDelayHaltCPU:
      function = 0x84000008;
      break;
    case kPERestartCPU:
    case kPEPanicRestartCPU:
      function = 0x84000009;
      break;
    default:
      return 0;
  }
  t970_halt_restart_seen[0] = type;
  if (type != kPEPanicRestartCPU && t970_audio_quiesce) t970_audio_quiesce();
'''
new_fn = '''// gts7xlwifi: PS_HOLD as the AP drives it; releasing it (writing 0) applies the PON's configured power-off type.
static constexpr uint64_t kT970PsHold = 0x0c264000;
static constexpr vm_size_t kT970PsHoldSize = 0x1000;
static int t970_halt_restart(unsigned type)
{
  uint64_t function;
  switch (type) {
    case kPEHaltCPU:
    case kPEUPSDelayHaltCPU:
      t970_halt_restart_seen[0] = type;
      if (t970_audio_quiesce) t970_audio_quiesce();
      // gts7xlwifi: the firmware's PSCI 1.1 does not implement SYSTEM_OFF (it reports SYSTEM_RESET unsupported and
      // returns from the SMC at once); XNU then panics and the APSS watchdog resets the SoC, which XBL takes as an
      // abnormal reset into EDL 9008 - what the iPad's slide-to-power-off hit. Configure the PM8150 PON for a complete
      // PMIC shutdown (vendor qpnp_pon_reset_config(PON_POWER_OFF_SHUTDOWN)) and only then release PS_HOLD: the PMIC
      // cuts power instead of resetting, so XBL never runs. Without a verified PON configuration PS_HOLD is left
      // alone (the default reset is the proven path to 9008) and the SMC below stays the harmless fallback.
      {
        char pon[160] = "";
        const int rc = boot_reset_pon_shutdown(pon, sizeof(pon));
        IOLog("T970PlatformPower: %s rc=%d\\n", pon, rc);
        if (!rc) {
          IODelay(200000);   // let the console drain before the supply goes away
          volatile uint32_t *pshold = (volatile uint32_t *)ml_io_map_unmappable((vm_offset_t)kT970PsHold, kT970PsHoldSize, 7);
          if (pshold) {
            *pshold = 0;
            __asm__ volatile("dsb sy" ::: "memory");
            t970_halt_restart_seen[1] = 0x504f4646;   // "POFF": PS_HOLD was released under PON shutdown
            IODelay(500000);
          } else {
            IOLog("T970PlatformPower: PS_HOLD map refused\\n");
          }
        }
      }
      function = 0x84000008;
      break;
    case kPERestartCPU:
    case kPEPanicRestartCPU:
      t970_halt_restart_seen[0] = type;
      if (type != kPEPanicRestartCPU && t970_audio_quiesce) t970_audio_quiesce();
      function = 0x84000009;
      break;
    default:
      return 0;
  }
'''
assert t.count(old_fn) == 1
t = t.replace(old_fn, new_fn, 1)
sp.write_text(t, encoding='utf-8')
print('ShengPlatformPower.cpp: halt path now PON SHUTDOWN + PS_HOLD release')
