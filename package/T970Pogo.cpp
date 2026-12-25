// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM-T970 (Galaxy Tab S7+ Wi-Fi) Book Cover Keyboard EF-DT970 (Pogo pins, STM32 MCU at I2C 0x2a).
// Ported to iPadOS 17.7.11 native IOHIDDevice Nubs (same mechanism as the verified buttonsOnly Nub):
//   - keyboard typing  -> standard 6KRO Boot Keyboard report on its own Nub (Usage 1/6)
//   - consumer FN keys -> bitmask Consumer Control report on its own Nub (Usage 12/1, incl. lid Power)
//   - touchpad         -> relative Mouse X/Y + left button + vertical wheel on its own Nub (Usage 1/2)
// Protocol from Samsung mainline samsung-stm32-pogo.c (JeyKul gts7xl-mainline 0001/0030/0046/0062/0092),
// hardware GPIO pinout from the same live-tested DT, pin tile mapping from T970Bluetooth.cpp (kTiles).
//
// Safety rules enforced here:
//   * NEVER write control commands to the MCU (no POGO_CMD_ABORT / MCU firmware writes).
//     Only the standard I2C register-read address phases are used (read-only).
//   * MCU RESET (GPIO 174) and BOOT (GPIO 172) pins are mapped input, bias-disable, OE=0 and never driven.
//   * Lid hall events come from POGO_ID_HALL packets over I2C (2=open, 3=closed), NOT GPIO 157.
//   * GPIO 43 (CONN) and GPIO 31 (INT) reads are logged with raw CFG words on serial so a mapping issue is visible.

#include "OriginalHidDeviceABI.h"
#include <IOKit/IOService.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <libkern/libkern.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSMetaClass.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <kern/clock.h>
#include <sys/param.h>
#include <sys/systm.h>
#include <pexpert/pexpert.h>
#include <string.h>

extern "C" {
volatile uint32_t t970_pogo_stats[30];
char t970_pogo_scan_text[64];
}
extern "C" size_t qcom_usb_debug_write(const void *, size_t) __attribute__((weak_import));
extern "C" volatile int32_t native_backlight_stats[16] __attribute__((weak));

namespace {

constexpr uint64_t kTlmmBase = 0x0f000000;
constexpr uint64_t kTileWest = 0x100000, kTileSouth = 0x500000, kTileNorth = 0x900000;
// From T970Bluetooth.cpp kTiles: 31=north, 43=south, 70=south, 125=south, 126=south, 172=west, 174=west.
enum { P_CONN, P_VDD, P_SDA, P_SCL, P_INT, P_RST, P_BOOT, P_COUNT };
struct PinInfo { uint64_t phys; const char *name; };
constexpr PinInfo kPins[P_COUNT] = {
    { kTlmmBase + kTileSouth + 43ULL * 0x1000, "conn43" },
    { kTlmmBase + kTileSouth + 70ULL * 0x1000, "vdd70" },
    { kTlmmBase + kTileSouth + 125ULL * 0x1000, "sda125" },
    { kTlmmBase + kTileSouth + 126ULL * 0x1000, "scl126" },
    { kTlmmBase + kTileNorth + 31ULL * 0x1000, "int31" },
    { kTlmmBase + kTileWest + 174ULL * 0x1000, "rst174" },
    { kTlmmBase + kTileWest + 172ULL * 0x1000, "boot172" },
};
constexpr uint32_t kCtlPullMask = 3u, kCtlPullUp = 3u, kCtlFuncMask = 0x3cu, kCtlOe = 1u << 9;
constexpr uint32_t kCtlDriveMask = 7u << 6, kCtlDrive16 = 7u << 6;
constexpr uint32_t kIoIn = 1u, kIoOut = 1u << 1;

struct Window { IOMemoryMap *map; volatile uint32_t *va; };
Window gPinW[P_COUNT];

uint32_t rdReg(int p, uint32_t off) {
    uint32_t v = gPinW[p].va[off / 4];
    __asm__ volatile("dsb sy" ::: "memory");
    return v;
}
void wrReg(int p, uint32_t off, uint32_t v) {
    gPinW[p].va[off / 4] = v;
    __asm__ volatile("dsb sy" ::: "memory");
}

bool mapPins() {
    for (unsigned i = 0; i < P_COUNT; ++i) {
        IODeviceMemory *m = IODeviceMemory::withRange(kPins[i].phys, 0x1000);
        if (!m) return false;
        IOMemoryMap *mm = m->map(kIOMapAnywhere | kIOMapInhibitCache);
        m->release();
        if (!mm) return false;
        gPinW[i].map = mm;
        gPinW[i].va = reinterpret_cast<volatile uint32_t *>(mm->getVirtualAddress());
        if (!gPinW[i].va) return false;
    }
    return true;
}

inline int pinGet(int p) { return (rdReg(p, 4) & kIoIn) ? 1 : 0; }
inline void odSet(int p, int hi) {
    if (hi) {
        wrReg(p, 0, rdReg(p, 0) & ~kCtlOe);
    } else {
        wrReg(p, 4, rdReg(p, 4) & ~kIoOut);
        wrReg(p, 0, rdReg(p, 0) | kCtlOe);
    }
}
void sleepUs(uint32_t us) { delay_for_interval(us, NSEC_PER_USEC); }
void sleepMs(uint32_t ms) { IOSleep(ms); }
uint64_t nowMs() {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000000ULL;
}
void logLine(const char *s) {
    if (&qcom_usb_debug_write) qcom_usb_debug_write(s, strlen(s));
}

// ---------------------------------------------------------------------------
// Pure read-only I2C open-drain bit-bang at ~100 kHz on GPIO 125/126
// ---------------------------------------------------------------------------
constexpr uint8_t kI2cAddr = 0x2a;
uint32_t gDelayUs = 4;
uint32_t gBusBusy, gBusLow;

void sclSet(int hi) {
    odSet(P_SCL, hi);
    if (hi) {
        for (int i = 0; i < 20 && !pinGet(P_SCL); ++i) sleepUs(2);
    }
}
void sdaSet(int hi) { odSet(P_SDA, hi); }
void i2cDelay() { sleepUs(gDelayUs); }
void i2cStart() {
    sdaSet(1); sclSet(1); i2cDelay();
    sdaSet(0); i2cDelay();
    sclSet(0); i2cDelay();
}
void i2cStop() {
    sdaSet(0); i2cDelay();
    sclSet(1); i2cDelay();
    sdaSet(1); i2cDelay();
}
int i2cWriteByte(uint8_t b) {
    for (int i = 7; i >= 0; --i) {
        sdaSet((b >> i) & 1);
        i2cDelay();
        sclSet(1);
        i2cDelay();
        sclSet(0);
        i2cDelay();
    }
    sdaSet(1);
    i2cDelay();
    sclSet(1);
    i2cDelay();
    int ack = pinGet(P_SDA) == 0 ? 0 : -1;
    sclSet(0);
    i2cDelay();
    return ack;
}
uint8_t i2cReadByte(int ack) {
    uint8_t b = 0;
    sdaSet(1);
    for (int i = 7; i >= 0; --i) {
        i2cDelay();
        sclSet(1);
        i2cDelay();
        if (pinGet(P_SDA)) b |= (uint8_t)(1u << i);
        sclSet(0);
    }
    sdaSet(ack ? 0 : 1);
    i2cDelay();
    sclSet(1);
    i2cDelay();
    sclSet(0);
    i2cDelay();
    sdaSet(1);
    return b;
}
int i2cXferOnce(const uint8_t *tx, int txLen, uint8_t *rx, int rxLen) {
    if (!pinGet(P_SCL) || !pinGet(P_SDA)) { ++gBusLow; t970_pogo_stats[16] = gBusLow; return -1; }
    if (tx && txLen > 0) {
        i2cStart();
        if (i2cWriteByte((uint8_t)((kI2cAddr << 1) | 0)) != 0) { i2cStop(); return -2; }
        for (int i = 0; i < txLen; ++i) {
            if (i2cWriteByte(tx[i]) != 0) { i2cStop(); return -3; }
        }
        i2cStop();
    }
    if (rx && rxLen > 0) {
        i2cStart();
        if (i2cWriteByte((uint8_t)((kI2cAddr << 1) | 1)) != 0) { i2cStop(); return -4; }
        for (int i = 0; i < rxLen; ++i) rx[i] = i2cReadByte(i < rxLen - 1 ? 1 : 0);
        i2cStop();
    }
    return 0;
}
int i2cXfer(const uint8_t *tx, int txLen, uint8_t *rx, int rxLen) {
    for (int r = 0; r < 3; ++r) {
        int rc = i2cXferOnce(tx, txLen, rx, rxLen);
        if (rc == 0) return 0;
        ++gBusBusy;
        t970_pogo_stats[15] = gBusBusy;
        sleepMs(6);
    }
    return -1;
}
// Pure read-only I2C ACK probe: START + address byte (W), read ACK bit, immediate STOP. No data bytes ever sent.
bool probeAddrAck(uint8_t addr7) {
    if (!pinGet(P_SCL) || !pinGet(P_SDA)) return false;
    i2cStart();
    int a = i2cWriteByte((uint8_t)((addr7 << 1) | 0));
    i2cStop();
    return a == 0;
}
void scanI2cAck() {
    int ackCount = 0;
    char tmp[60];
    int pos = 0;
    tmp[0] = 0;
    for (uint8_t a = 0x08; a <= 0x77; ++a) {
        if (probeAddrAck(a)) {
            ++ackCount;
            if (ackCount <= 12 && pos < 50) {
                int n = snprintf(tmp + pos, sizeof(tmp) - (size_t)pos, "%s%02x", ackCount > 1 ? "," : "", a);
                if (n > 0) pos += n;
            }
        }
    }
    char out[64];
    if (!pinGet(P_SDA)) {
        snprintf(out, sizeof(out), "SDA_LOW_HW!");
    } else if (!pinGet(P_SCL)) {
        snprintf(out, sizeof(out), "SCL_LOW_HW!");
    } else if (ackCount == 0) {
        snprintf(out, sizeof(out), "none");
    } else if (ackCount > 20) {
        snprintf(out, sizeof(out), "ALL_ACK(sda_stuck)!");
    } else {
        snprintf(out, sizeof(out), "%s", tmp);
    }
    snprintf(t970_pogo_scan_text, sizeof(t970_pogo_scan_text), "%s", out);
}

int regRead(uint8_t id, uint8_t reg, uint8_t *val, uint32_t wantLen) {
    uint8_t req[3] = { 4, 0, id };
    if (i2cXfer(req, 3, nullptr, 0)) return -1;
    if (i2cXfer(&reg, 1, nullptr, 0)) return -2;
    uint8_t hdr[3] = { 0, 0, 0 };
    if (i2cXfer(nullptr, 0, hdr, 3)) return -3;
    uint32_t size = (uint32_t)hdr[0] | ((uint32_t)hdr[1] << 8);
    if (size <= 3 || size - 3 > wantLen || size - 3 > 96) return -4;
    if (i2cXfer(nullptr, 0, val, (int)(size - 3))) return -5;
    return (int)(size - 3);
}

// ---------------------------------------------------------------------------
// HID Nubs (same IOHIDDevice pattern as NativeHidInput buttonsOnly)
// ---------------------------------------------------------------------------
static const unsigned char kKbdDesc[] = {
    0x05, 0x01, 0x09, 0x06, 0xa1, 0x01, 0x85, 0x01,
    0x05, 0x07, 0x19, 0xe0, 0x29, 0xe7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x08, 0x81, 0x03,
    0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65, 0x19, 0x00, 0x29, 0x65,
    0x81, 0x00, 0xc0
};
// Consumer Fn Nub: Report ID 1, 10 usage bits + 6 padding bits = 2 data bytes.
// bit0=0x30 Power, 1=0xe9 Vol+, 2=0xea Vol-, 3=0xe2 Mute, 4=0x40 Menu,
// bit5=0xcd PlayPause, 6=0xb5 Next, 7=0xb6 Prev, 8=0x6f Bright+, 9=0x70 Bright-.
enum {
    FNB_POWER = 1u << 0, FNB_VUP = 1u << 1, FNB_VDN = 1u << 2, FNB_MUTE = 1u << 3,
    FNB_MENU = 1u << 4, FNB_PLAY = 1u << 5, FNB_NEXT = 1u << 6, FNB_PREV = 1u << 7,
    FNB_BUP = 1u << 8, FNB_BDN = 1u << 9,
};
static const unsigned char kFnDesc[] = {
    0x05, 0x0c, 0x09, 0x01, 0xa1, 0x01, 0x85, 0x01,
    0x15, 0x00, 0x25, 0x01, 0x75, 0x01,
    0x09, 0x30, 0x09, 0xe9, 0x09, 0xea, 0x09, 0xe2, 0x09, 0x40,
    0x09, 0xcd, 0x09, 0xb5, 0x09, 0xb6, 0x09, 0x6f, 0x09, 0x70,
    0x95, 0x0a, 0x81, 0x02,
    0x95, 0x06, 0x81, 0x03,
    0xc0
};
static const unsigned char kMouseDesc[] = {
    0x05, 0x01, 0x09, 0x02, 0xa1, 0x01, 0x85, 0x01,
    0x09, 0x01, 0xa1, 0x00,
    0x05, 0x09, 0x19, 0x01, 0x29, 0x03, 0x15, 0x00, 0x25, 0x01,
    0x95, 0x03, 0x75, 0x01, 0x81, 0x02,
    0x95, 0x01, 0x75, 0x05, 0x81, 0x03,
    0x05, 0x01, 0x09, 0x30, 0x09, 0x31, 0x15, 0x81, 0x25, 0x7f,
    0x75, 0x08, 0x95, 0x02, 0x81, 0x06,
    0x09, 0x38, 0x15, 0x81, 0x25, 0x7f, 0x75, 0x08, 0x95, 0x01, 0x81, 0x06,
    0xc0, 0xc0
};

struct KbdSnap { uint8_t mods; uint8_t keys[8]; int count; };
struct MouseAcc { int32_t dx, dy, wheel; uint8_t buttons; };

IOLock *gSnapLock = nullptr;
KbdSnap gKbdSnap;
uint32_t gFnBits;
MouseAcc gMouseAcc;

}  // namespace (helpers above; IOHIDDevice subclass must be at global scope)

class T970PogoNub : public IOHIDDevice {
    OSDeclareDefaultStructors(T970PogoNub)
    int mMode;
    IOWorkLoop *inputLoop;

    static IOReturn sendKbdAction(OSObject *owner, void *, void *, void *, void *) {
        T970PogoNub *self = OSDynamicCast(T970PogoNub, owner);
        if (!self) return kIOReturnBadArgument;
        KbdSnap s;
        IOLockLock(gSnapLock);
        s = gKbdSnap;
        IOLockUnlock(gSnapLock);
        unsigned char rep[9] = { 1, s.mods, 0, 0, 0, 0, 0, 0, 0 };
        for (int i = 0; i < s.count && i < 6; ++i) rep[3 + i] = s.keys[i];
        IOBufferMemoryDescriptor *b = IOBufferMemoryDescriptor::withBytes(rep, sizeof(rep), kIODirectionNone);
        IOReturn r = b ? self->handleReport(b, 0, 0) : kIOReturnNoMemory;
        OSSafeReleaseNULL(b);
        return r;
    }
    static IOReturn sendFnAction(OSObject *owner, void *, void *, void *, void *) {
        T970PogoNub *self = OSDynamicCast(T970PogoNub, owner);
        if (!self) return kIOReturnBadArgument;
        IOLockLock(gSnapLock);
        uint32_t bits = gFnBits;
        IOLockUnlock(gSnapLock);
        unsigned char rep[3] = { 1, (unsigned char)(bits & 0xffu), (unsigned char)((bits >> 8) & 0xffu) };
        IOBufferMemoryDescriptor *b = IOBufferMemoryDescriptor::withBytes(rep, sizeof(rep), kIODirectionNone);
        IOReturn r = b ? self->handleReport(b, 0, 0) : kIOReturnNoMemory;
        OSSafeReleaseNULL(b);
        return r;
    }
    static IOReturn sendMouseAction(OSObject *owner, void *, void *, void *, void *) {
        T970PogoNub *self = OSDynamicCast(T970PogoNub, owner);
        if (!self) return kIOReturnBadArgument;
        IOLockLock(gSnapLock);
        uint8_t btn = gMouseAcc.buttons;
        int32_t dx = gMouseAcc.dx, dy = gMouseAcc.dy, wh = gMouseAcc.wheel;
        if (dx > 120) dx = 120; if (dx < -120) dx = -120;
        if (dy > 120) dy = 120; if (dy < -120) dy = -120;
        if (wh > 120) wh = 120; if (wh < -120) wh = -120;
        gMouseAcc.dx -= dx; gMouseAcc.dy -= dy; gMouseAcc.wheel -= wh;
        IOLockUnlock(gSnapLock);
        unsigned char rep[5] = { 1, btn, (unsigned char)(int8_t)dx, (unsigned char)(int8_t)dy, (unsigned char)(int8_t)wh };
        IOBufferMemoryDescriptor *b = IOBufferMemoryDescriptor::withBytes(rep, sizeof(rep), kIODirectionNone);
        IOReturn r = b ? self->handleReport(b, 0, 0) : kIOReturnNoMemory;
        OSSafeReleaseNULL(b);
        if (r == kIOReturnSuccess) t970_pogo_stats[12] = t970_pogo_stats[12] + 1;
        return r;
    }
public:
    void configureMode(int m) { mMode = m; inputLoop = nullptr; }
    IOWorkLoop *getWorkLoop() const override { return inputLoop; }
    OSString *newTransportString() const override {
        return OSString::withCString(mMode == 1 ? "SPMI" : "I2C");
    }
    OSString *newProductString() const override {
        if (mMode == 0) return OSString::withCString("Samsung Book Cover Keyboard");
        if (mMode == 1) return OSString::withCString("Samsung Book Cover Fn Keys");
        return OSString::withCString("Samsung Book Cover Touchpad");
    }
    IOReturn newReportDescriptor(IOMemoryDescriptor **out) const override {
        if (!out) return kIOReturnBadArgument;
        const unsigned char *d = kKbdDesc;
        unsigned n = sizeof(kKbdDesc);
        if (mMode == 1) { d = kFnDesc; n = sizeof(kFnDesc); }
        else if (mMode == 2) { d = kMouseDesc; n = sizeof(kMouseDesc); }
        *out = IOBufferMemoryDescriptor::withBytes(d, n, kIODirectionNone);
        return *out ? kIOReturnSuccess : kIOReturnNoMemory;
    }
    bool start(IOService *provider) override {
        inputLoop = IOWorkLoop::workLoop();
        if (!inputLoop) return false;
        if (!setProperty("HIDDefaultBehavior", true)) return false;
        setProperty("Built-In", true);
        if (!IOHIDDevice::start(provider)) return false;
        return true;
    }
    void stop(IOService *provider) override {
        IOHIDDevice::stop(provider);
    }
    void free() override {
        OSSafeReleaseNULL(inputLoop);
        IOHIDDevice::free();
    }
    void flushKbd() { if (inputLoop) inputLoop->runAction(&T970PogoNub::sendKbdAction, this); }
    void flushFn() { if (inputLoop) inputLoop->runAction(&T970PogoNub::sendFnAction, this); }
    void flushMouse(bool force) {
        IOLockLock(gSnapLock);
        bool pending = force || gMouseAcc.dx || gMouseAcc.dy || gMouseAcc.wheel;
        IOLockUnlock(gSnapLock);
        if (inputLoop && pending) inputLoop->runAction(&T970PogoNub::sendMouseAction, this);
    }
};
OSDefineMetaClassAndStructors(T970PogoNub, IOHIDDevice)

namespace {
T970PogoNub *gNubKbd, *gNubFn, *gNubMouse;

// ---------------------------------------------------------------------------
// Matrix keymap: (row, col) -> HID page<<8 | usage (from stock linux:keymap).
// Private Samsung codes (464, 531, 532, 701, 705, 706, 710, 709) send nothing.
// ---------------------------------------------------------------------------
static const uint16_t kKeyMap[8][24] = {
    { 0x0000, 0x0000, 0x0000, 0x0000, 0x071d, 0x0764, 0x0000, 0x0719, 0x0710, 0x0751, 0x0000, 0x072c, 0x0752, 0x0000, 0x0000, 0x0000, 0x0729, 0x0cea, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000 },
    { 0x0000, 0x0000, 0x0000, 0x07e3, 0x0704, 0x071b, 0x0707, 0x0705, 0x0000, 0x0736, 0x0737, 0x0738, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0ce9, 0x0000, 0x0000, 0x0000, 0x0000, 0x074a, 0x0000 },
    { 0x0000, 0x0000, 0x0790, 0x0000, 0x0714, 0x0000, 0x0706, 0x0709, 0x070d, 0x070e, 0x070f, 0x0733, 0x0000, 0x0728, 0x0000, 0x0000, 0x0c40, 0x0cb6, 0x0000, 0x0000, 0x0000, 0x0000, 0x074b, 0x0000 },
    { 0x0000, 0x0000, 0x07e2, 0x0000, 0x072b, 0x071a, 0x0708, 0x070a, 0x070b, 0x070c, 0x0734, 0x0713, 0x0000, 0x0000, 0x0000, 0x0000, 0x0c40, 0x0ccd, 0x0000, 0x0000, 0x0000, 0x0000, 0x074e, 0x0000 },
    { 0x0739, 0x07e6, 0x0000, 0x0000, 0x071e, 0x071f, 0x0720, 0x0715, 0x0718, 0x0725, 0x0712, 0x0727, 0x0000, 0x0000, 0x0000, 0x0731, 0x0c70, 0x0cb5, 0x0000, 0x0000, 0x0000, 0x0000, 0x074d, 0x0000 },
    { 0x0000, 0x07e0, 0x0000, 0x074f, 0x0735, 0x073d, 0x0740, 0x0717, 0x071c, 0x0743, 0x072f, 0x072a, 0x0000, 0x072d, 0x0000, 0x0730, 0x0c6f, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000 },
    { 0x07e5, 0x0750, 0x0000, 0x0000, 0x073a, 0x073c, 0x073f, 0x0721, 0x0724, 0x0742, 0x0726, 0x0745, 0x0711, 0x0000, 0x0000, 0x0000, 0x07e3, 0x074c, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000 },
    { 0x07e1, 0x0000, 0x0000, 0x0716, 0x0729, 0x073b, 0x073e, 0x0722, 0x0723, 0x0741, 0x072e, 0x0744, 0x0000, 0x0746, 0x074c, 0x0000, 0x0ce2, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000 },
};

uint32_t heldBits[6];  // r*24+c bitmask (192 bits)
// Consumer keys tracked by (page<<8|usage) key so duplicate usage positions don't drop each other's releases.
struct HeldU { uint16_t mapped; uint16_t count; };
HeldU heldUsages[16];

int consumerUsageToFnIndex(uint16_t usage) {
    switch (usage) {
        case 0x30: return 0;  // FNB_POWER (lid pulse)
        case 0xe9: return 1;  // VUP
        case 0xea: return 2;  // VDN
        case 0xe2: return 3;  // MUTE
        case 0x40: return 4;  // MENU
        case 0xcd: return 5;  // PLAY
        case 0xb5: return 6;  // NEXT
        case 0xb6: return 7;  // PREV
        case 0x6f: return 8;  // BRIGHT UP
        case 0x70: return 9;  // BRIGHT DOWN
        default: return -1;
    }
}
uint16_t gFnCounts[10];

void rebuildHeldStateAndPush(bool push) {
    IOLockLock(gSnapLock);
    uint8_t mods = 0;
    uint8_t keys[8];
    int cnt = 0;
    for (int i = 0; i < 8; ++i) keys[i] = 0;
    // Keyboard modifiers 0xe0..0xe7 from heldUsages
    for (int i = 0; i < 16; ++i) {
        if (!heldUsages[i].count) continue;
        uint16_t m = heldUsages[i].mapped;
        if ((m >> 8) == 0x07) {
            uint16_t u = m & 0xff;
            if (u >= 0xe0 && u <= 0xe7) mods |= (uint8_t)(1u << (u - 0xe0));
        }
    }
    for (int i = 0; i < 16; ++i) {
        if (!heldUsages[i].count) continue;
        uint16_t m = heldUsages[i].mapped;
        if ((m >> 8) == 0x07) {
            uint16_t u = m & 0xff;
            if (u >= 0xe0 && u <= 0xe7) continue;
            if (cnt < 6) keys[cnt++] = (uint8_t)u;
        }
    }
    gKbdSnap.mods = mods;
    gKbdSnap.count = cnt;
    for (int i = 0; i < 8; ++i) gKbdSnap.keys[i] = keys[i];
    IOLockUnlock(gSnapLock);
    if (push && gNubKbd) gNubKbd->flushKbd();
}

void setKeyState(uint16_t mapped, bool down) {
    if (!mapped) return;
    uint16_t page = mapped >> 8, usage = mapped & 0xff;
    if (page == 0x07) {
        int found = -1, empty = -1;
        for (int i = 0; i < 16; ++i) {
            if (heldUsages[i].mapped == mapped && heldUsages[i].count) { found = i; break; }
            if (empty < 0 && !heldUsages[i].count) empty = i;
        }
        if (down) {
            if (found >= 0) heldUsages[found].count = (uint16_t)(heldUsages[found].count + 1);
            else if (empty >= 0) { heldUsages[empty].mapped = mapped; heldUsages[empty].count = 1; }
            t970_pogo_stats[11] = t970_pogo_stats[11] + 1;
        } else {
            if (found >= 0) heldUsages[found].count = heldUsages[found].count > 1 ? (uint16_t)(heldUsages[found].count - 1) : 0;
            t970_pogo_stats[11] = t970_pogo_stats[11] + 1;
        }
        rebuildHeldStateAndPush(true);
    } else if (page == 0x0c) {
        int idx = consumerUsageToFnIndex(usage);
        if (idx <= 0) return;  // index 0 (Power) reserved for lid pulse, never matrix
        IOLockLock(gSnapLock);
        if (down) gFnCounts[idx] = (uint16_t)(gFnCounts[idx] + 1);
        else if (gFnCounts[idx]) gFnCounts[idx] = (uint16_t)(gFnCounts[idx] - 1);
        uint32_t b = gFnBits & FNB_POWER;
        for (int i = 1; i < 10; ++i) if (gFnCounts[i]) b |= (1u << i);
        gFnBits = b;
        IOLockUnlock(gSnapLock);
        t970_pogo_stats[13] = t970_pogo_stats[13] + 1;
        if (gNubFn) gNubFn->flushFn();
    }
}

void releaseAllKeysAndTrackpad() {
    for (int i = 0; i < 16; ++i) { heldUsages[i].mapped = 0; heldUsages[i].count = 0; }
    for (unsigned i = 0; i < 6; ++i) heldBits[i] = 0;
    rebuildHeldStateAndPush(true);
    bool fnChanged = false, btnChanged = false;
    IOLockLock(gSnapLock);
    for (int i = 1; i < 10; ++i) {
        if (gFnCounts[i]) { gFnCounts[i] = 0; fnChanged = true; }
    }
    uint32_t rebuilt = gFnBits & FNB_POWER;
    for (int i = 1; i < 10; ++i) if (gFnCounts[i]) rebuilt |= (1u << i);
    gFnBits = rebuilt;
    if (gMouseAcc.buttons != 0) { gMouseAcc.buttons = 0; btnChanged = true; }
    IOLockUnlock(gSnapLock);
    if (fnChanged && gNubFn) gNubFn->flushFn();
    if (btnChanged && gNubMouse) gNubMouse->flushMouse(true);
}

// Trackpad state
uint32_t tpPrevX, tpPrevY, tpPrevSlot = 3;
bool tpPrevDown, tpPrevBtn, tpPrevScroll;
int32_t gScrollRemY;
uint32_t gPogoOpt = 1;

void processKeypad(const uint8_t *data, uint32_t len) {
    unsigned n = len / 2;
    for (unsigned i = 0; i < n; ++i) {
        uint16_t ev = (uint16_t)(data[i * 2] | (data[i * 2 + 1] << 8));
        bool down = (ev & 1) != 0;
        uint32_t col = (ev >> 1) & 0x1fu, row = (ev >> 6) & 0x7u;
        if (col >= 24) continue;
        uint16_t mapped = kKeyMap[row][col];
        unsigned bit = row * 24 + col;
        if (down) heldBits[bit / 32] |= (1u << (bit % 32));
        else heldBits[bit / 32] &= ~(1u << (bit % 32));
        setKeyState(mapped, down);
    }
}

void processTouchpad(const uint8_t *data, uint32_t len, uint32_t pogoOpt) {
    if (len != 22) return;
    uint16_t status = (uint16_t)(data[0] | (data[1] << 8));
    t970_pogo_stats[19] = status | ((uint32_t)data[3] << 16);
    bool btnLeft = ((status & 0x8000u) != 0) && ((data[3] & 1u) != 0);
    uint32_t fx[3] = {0, 0, 0}, fy[3] = {0, 0, 0}, slot0 = 3, fingers = 0;
    for (unsigned i = 0; i < 3; ++i) {
        const uint8_t *f = data + 4 + i * 6;
        uint32_t x = f[0] | (f[1] << 8), y = f[2] | (f[3] << 8);
        if ((f[5] & 1u) && x < 2560u && y < 1600u) {
            if (!fingers) slot0 = i;
            fx[fingers] = x; fy[fingers] = y;
            ++fingers;
        }
    }
    bool scroll = (pogoOpt & 1u) && fingers == 2;
    int32_t dx = 0, dy = 0;
    if (fingers && (scroll ? tpPrevScroll : (tpPrevDown && slot0 == tpPrevSlot))) {
        uint32_t px = scroll ? (fx[0] + fx[1]) / 2 : fx[0];
        uint32_t py = scroll ? (fy[0] + fy[1]) / 2 : fy[0];
        dx = (int32_t)px - (int32_t)tpPrevX;
        dy = (int32_t)py - (int32_t)tpPrevY;
    }
    if (fingers) {
        tpPrevX = scroll ? (fx[0] + fx[1]) / 2 : fx[0];
        tpPrevY = scroll ? (fy[0] + fy[1]) / 2 : fy[0];
    }
    tpPrevScroll = scroll;
    tpPrevDown = fingers && !scroll;
    tpPrevSlot = slot0;

    bool btnChanged = (btnLeft != tpPrevBtn);
    IOLockLock(gSnapLock);
    if (dx || dy) {
        if (scroll) {
            gScrollRemY += dy;
            int32_t ticks = gScrollRemY / 12;
            gScrollRemY -= ticks * 12;
            gMouseAcc.wheel += ticks;
        } else {
            gMouseAcc.dx += dx;
            gMouseAcc.dy += dy;
        }
    }
    if (btnChanged) gMouseAcc.buttons = btnLeft ? 1u : 0u;
    IOLockUnlock(gSnapLock);
    tpPrevBtn = btnLeft;
    if (gNubMouse) gNubMouse->flushMouse(btnChanged);
}

// ---------------------------------------------------------------------------
// MCU protocol loop (read-only)
// ---------------------------------------------------------------------------
void pwrSet(int on) {
    if (on) wrReg(P_VDD, 4, rdReg(P_VDD, 4) | kIoOut);
    else wrReg(P_VDD, 4, rdReg(P_VDD, 4) & ~kIoOut);
}
void drivePinOut(int p, int level) {
    uint32_t io = rdReg(p, 4);
    if (level) io |= kIoOut; else io &= ~kIoOut;
    wrReg(p, 4, io);
    // 16 mA drive (DRV_STR bits 6..8 = 7) + pull-up when driven high: NRST still read back 0 at 2 mA (11e).
    uint32_t ctl = rdReg(p, 0) & ~(kCtlFuncMask | kCtlPullMask | kCtlOe | kCtlDriveMask);
    ctl |= kCtlOe | kCtlDrive16 | (level ? kCtlPullUp : 0u);
    wrReg(p, 0, ctl);
}
// Stock Samsung stm32_sysboot_disconnect(): BOOT0 (DTS mcu_swclk = GPIO 172) driven LOW -> main flash;
// NRST (GPIO 174) pulsed low then driven HIGH (kept driven high as stock leaves it), then 150ms MCU boot.
void releaseMcuFromResetStock() {
    drivePinOut(P_BOOT, 0);
    drivePinOut(P_RST, 0);
    sleepMs(5);
    drivePinOut(P_RST, 1);
    sleepMs(150);
}
bool gPowered;
void pogoPower(bool on) {
    if (on == gPowered) return;
    if (on) {
        pwrSet(1);
        sleepMs(50);
        releaseMcuFromResetStock();
        for (int p = 0; p < 9; ++p) { sclSet(0); sleepUs(5); sclSet(1); sleepUs(5); }
        i2cStop();
        char b[96];
        int n = snprintf(b, sizeof(b), "POGO after stock reset: CONN=%d INT=%d SDA=%d SCL=%d RST=%d BOOT=%d\n",
                         pinGet(P_CONN), pinGet(P_INT), pinGet(P_SDA), pinGet(P_SCL), pinGet(P_RST), pinGet(P_BOOT));
        if (n > 0) logLine(b);
        t970_pogo_stats[4] = t970_pogo_stats[4] + 1;
    } else {
        drivePinOut(P_RST, 0);
        drivePinOut(P_BOOT, 0);
        pwrSet(0);
        releaseAllKeysAndTrackpad();
    }
    gPowered = on;
}

void handshake() {
    static const struct { uint8_t id, reg, len; } steps[] = {
        { 1, 0x02, 4 }, { 1, 0x01, 1 }, { 1, 0x03, 4 },
        { 2, 0x18, 6 }, { 2, 0x19, 2 }, { 2, 0x1a, 4 },
    };
    t970_pogo_stats[5] = t970_pogo_stats[5] + 1;
    uint32_t fails0 = t970_pogo_stats[6];
    uint8_t modeVal = 0;
    uint8_t ver[4] = {0, 0, 0, 0};
    for (unsigned i = 0; i < 6; ++i) {
        uint8_t val[8] = {0};
        int rc = regRead(steps[i].id, steps[i].reg, val, steps[i].len);
        if (rc < 0) t970_pogo_stats[6] = t970_pogo_stats[6] + 1;
        else {
            if (steps[i].id == 1 && steps[i].reg == 0x01) modeVal = val[0];
            if (steps[i].id == 1 && steps[i].reg == 0x02) memcpy(ver, val, 4);
        }
        if (steps[i].id == 1 && steps[i].reg == 0x01) sleepMs(200);
    }
    char line[128];
    int n = snprintf(line, sizeof(line), "POGO hs #%u ver=%02x.%02x.%02x.%02x mode=%u fail=%u\n",
                     t970_pogo_stats[5], ver[0], ver[1], ver[2], ver[3], modeVal, t970_pogo_stats[6] - fails0);
    if (n > 0) logLine(line);
}

bool readFrame(uint64_t *lastHsMs, uint32_t hsCooldownMs) {
    uint8_t req[3] = { 3, 0, 1 };
    if (i2cXfer(req, 3, nullptr, 0)) { t970_pogo_stats[17] = t970_pogo_stats[17] + 1; return false; }
    uint8_t hdr[3] = { 0, 0, 0 };
    if (i2cXfer(nullptr, 0, hdr, 3)) { t970_pogo_stats[17] = t970_pogo_stats[17] + 1; return false; }
    uint32_t size = (uint32_t)hdr[0] | ((uint32_t)hdr[1] << 8);
    uint8_t id = hdr[2];
    if (size <= 3 || size - 3 > 100u) {
        uint64_t now = nowMs();
        if (id && id != 0xff && id != t970_pogo_stats[10]) {
            t970_pogo_stats[10] = id;  // keyboard model ID (EF-DT970 = 0x01)
            char ml[64];
            int mn = snprintf(ml, sizeof(ml), "POGO keyboard model=0x%02x\n", id);
            if (mn > 0) logLine(ml);
        }
        if (now - *lastHsMs >= hsCooldownMs) {
            *lastHsMs = now;
            handshake();
        }
        return true;
    }
    uint32_t payloadLen = size - 3;
    uint8_t data[100];
    if (i2cXfer(nullptr, 0, data, (int)payloadLen)) { t970_pogo_stats[17] = t970_pogo_stats[17] + 1; return false; }
    if (id == 3) t970_pogo_stats[7] = t970_pogo_stats[7] + 1;
    else if (id == 2) t970_pogo_stats[8] = t970_pogo_stats[8] + 1;
    else if (id == 4) t970_pogo_stats[9] = t970_pogo_stats[9] + 1;
    if (payloadLen >= 3 && data[0] == 0x03 && data[1] == 0x00 && data[2] == 0x05) return true;

    if (id == 3) {
        processKeypad(data, payloadLen);
    } else if (id == 2) {
        processTouchpad(data, payloadLen, gPogoOpt);
    } else if (id == 4) {
        releaseAllKeysAndTrackpad();
        uint8_t h = payloadLen >= 1 ? data[0] : 0;
        t970_pogo_stats[14] = h;
    }
    return true;
}

void pogoThread(void *, wait_result_t) {
    thread_set_thread_name(current_thread(), "t970-pogo");
    t970_pogo_stats[0] = 1;
    if (!mapPins()) {
        logLine("POGO: pin map FAILED\n");
        t970_pogo_stats[0] = 0xffff0001;
        return;
    }
    // Configure pins cleanly (function 0 GPIO, OE off on inputs, preserve drive strength).
    for (int p = 0; p < P_COUNT; ++p) {
        uint32_t cfg = rdReg(p, 0);
        uint32_t io = rdReg(p, 4);
        char dbg[128];
        int n = snprintf(dbg, sizeof(dbg), "POGO pin %s phys=%#llx cfg0=%#x io0=%#x\n", kPins[p].name,
                         (unsigned long long)kPins[p].phys, cfg, io);
        if (n > 0) logLine(dbg);
    }
    // VDD_EN: output, start low
    wrReg(P_VDD, 4, rdReg(P_VDD, 4) & ~kIoOut);
    wrReg(P_VDD, 0, ((rdReg(P_VDD, 0) & ~(kCtlFuncMask | kCtlPullMask | kCtlOe)) | kCtlOe));
    // CONN: gpio input, bias-disable (stock conn-pins)
    wrReg(P_CONN, 0, rdReg(P_CONN, 0) & ~(kCtlFuncMask | kCtlPullMask | kCtlOe));
    // INT: gpio input, pull-up, OE off
    wrReg(P_INT, 0, ((rdReg(P_INT, 0) & ~(kCtlFuncMask | kCtlPullMask | kCtlOe)) | kCtlPullUp));
    // SDA/SCL: gpio input, pull-up, OE off (open-drain idle)
    wrReg(P_SDA, 0, ((rdReg(P_SDA, 0) & ~(kCtlFuncMask | kCtlPullMask | kCtlOe)) | kCtlPullUp));
    wrReg(P_SCL, 0, ((rdReg(P_SCL, 0) & ~(kCtlFuncMask | kCtlPullMask | kCtlOe)) | kCtlPullUp));
    sdaSet(1); sclSet(1);
    // MCU BOOT0 (172, stock mcu_swclk) driven LOW = boot from main flash; NRST (174) released HIGH (stock state).
    drivePinOut(P_BOOT, 0);
    drivePinOut(P_RST, 1);

    {
        char dbg[128];
        int n = snprintf(dbg, sizeof(dbg), "POGO pins ready raw: CONN=%d INT=%d SCL=%d SDA=%d RST=%d BOOT=%d\n",
                         pinGet(P_CONN), pinGet(P_INT), pinGet(P_SCL), pinGet(P_SDA), pinGet(P_RST), pinGet(P_BOOT));
        if (n > 0) logLine(dbg);
    }
    logLine("POGO thread running (read-only MCU access, Hall via I2C)\n");

    uint64_t startedMs = nowMs(), lastHsMs = 0, connZeroSince = startedMs, lastProbeMs = 0, lastIntLowMs = startedMs;
    int forceVddArg = -1;
    { unsigned fv = 0; if (PE_parse_boot_argn("t970-pogo-force-vdd", &fv, sizeof(fv))) forceVddArg = (int)(fv ? 1 : 0); }
    bool forceVdd = (forceVddArg == 1);
    bool intPollMode = false;
    uint32_t hallState = 0xffffffffu;
    uint64_t powerReleaseAtMs = 0, lastPollMs = 0, lastScanMs = 0;
    snprintf(t970_pogo_scan_text, sizeof(t970_pogo_scan_text), "pending");
    gPogoOpt = 1;
    PE_parse_boot_argn("t970-pogo-opt", &gPogoOpt, sizeof(gPogoOpt));

    for (;;) {
        uint64_t now = nowMs();
        int conn = pinGet(P_CONN);
        int intLevel = pinGet(P_INT);
        t970_pogo_stats[1] = (uint32_t)conn;
        t970_pogo_stats[2] = (uint32_t)intLevel;
        // Live pin register readback into slots 20..23 (readable over 10s serial telemetry after USB is up)
        t970_pogo_stats[20] = rdReg(P_CONN, 0) & 0x3ffu;
        t970_pogo_stats[21] = rdReg(P_VDD, 0) & 0x3ffu;
        t970_pogo_stats[22] = (rdReg(P_SDA, 4) & 3u) | ((rdReg(P_SCL, 4) & 3u) << 2) | ((rdReg(P_VDD, 4) & 3u) << 4);
        t970_pogo_stats[23] = rdReg(P_SDA, 0) & 0x3ffu;
        t970_pogo_stats[24] = rdReg(P_RST, 0) & 0x3ffu;
        t970_pogo_stats[25] = rdReg(P_RST, 4) & 0x3ffu;
        t970_pogo_stats[26] = rdReg(P_BOOT, 0) & 0x3ffu;
        t970_pogo_stats[27] = rdReg(P_BOOT, 4) & 0x3ffu;
        t970_pogo_stats[28] = rdReg(P_VDD, 4) & 0x3ffu;
        t970_pogo_stats[29] = rdReg(P_CONN, 4) & 0x3ffu;

        if (gPowered && (lastScanMs == 0 || now - lastScanMs >= 10000)) {
            lastScanMs = now;
            scanI2cAck();
        }

        // Complete pending synthetic Power press (lid wake/lock) non-blockingly.
        if (powerReleaseAtMs && now >= powerReleaseAtMs) {
            IOLockLock(gSnapLock);
            gFnBits &= ~FNB_POWER;
            IOLockUnlock(gSnapLock);
            if (gNubFn) gNubFn->flushFn();
            powerReleaseAtMs = 0;
        }

        if (conn == 0) {
            if (now - connZeroSince > 3000) {
                if (!forceVdd && forceVddArg != 0) {
                    forceVdd = true;
                    logLine("POGO: CONN stays 0 >3s, entering Force-VDD auto-detect mode\n");
                }
            }
        } else {
            connZeroSince = now;
            if (forceVdd && forceVddArg < 0) {
                forceVdd = false;
                intPollMode = false;
                logLine("POGO: CONN high again, leaving Force-VDD mode\n");
            }
        }

        // HALL state -> lid screen lock/wake (track in loop from t970_pogo_stats[14] updated in readFrame)
        {
            uint32_t h = t970_pogo_stats[14];
            if (h != hallState) {
                bool first = (hallState == 0xffffffffu);
                hallState = h;
                bool screenOn = true;
                if (&native_backlight_stats) screenOn = native_backlight_stats[2] > 0;
                if (!first && !powerReleaseAtMs) {
                    if (h == 3 && screenOn) {
                        // Cover closed over screen: press Power to lock.
                        IOLockLock(gSnapLock);
                        gFnBits |= FNB_POWER;
                        IOLockUnlock(gSnapLock);
                        if (gNubFn) gNubFn->flushFn();
                        powerReleaseAtMs = now + 70;
                        t970_pogo_stats[18] = t970_pogo_stats[18] + 1;
                        logLine("POGO cover CLOSED: screen lock pulse\n");
                    } else if (h == 2 && !screenOn) {
                        // Cover opened while screen off: press Power to wake.
                        IOLockLock(gSnapLock);
                        gFnBits |= FNB_POWER;
                        IOLockUnlock(gSnapLock);
                        if (gNubFn) gNubFn->flushFn();
                        powerReleaseAtMs = now + 70;
                        t970_pogo_stats[18] = t970_pogo_stats[18] + 1;
                        logLine("POGO cover OPEN: screen wake pulse\n");
                    }
                }
            }
        }

        if (!forceVdd) {
            // Standard stock CONN-gated power handling.
            if (!conn) {
                pogoPower(false);
                intPollMode = false;
                sleepMs(50);
                continue;
            }
            if (!gPowered) {
                pogoPower(true);
                lastHsMs = 0;
                lastIntLowMs = now;
                sleepMs(30);
                continue;
            }
        } else {
            // Force-VDD mode: keep 3.3V rail on without cycling, recover bus if stuck low.
            if (!gPowered) {
                pogoPower(true);
                lastIntLowMs = now;
                sleepMs(30);
                continue;
            }
            static uint64_t lastRstRetryMs = 0;
            if (t970_pogo_stats[10] == 0 && (lastRstRetryMs == 0 || now - lastRstRetryMs >= 20000)) {
                // Never received any valid MCU frame/model yet: power-cycle VDD (like stock's 250ms re-enable after a low CONN),
                // then re-run the stock reset release (pure GPIO, no flash writes).
                lastRstRetryMs = now;
                pwrSet(0);
                sleepMs(150);
                pwrSet(1);
                sleepMs(60);
                releaseMcuFromResetStock();
                lastHsMs = 0;
                logLine("POGO: no MCU frame yet -> VDD power-cycle + stock NRST pulse retried\n");
            }
            if (!pinGet(P_SCL) || !pinGet(P_SDA)) {
                // Bus held low by MCU: unpowered or mid-byte. Gentle recovery clocks, no power cycling.
                for (int k = 0; k < 9 && !pinGet(P_SDA); ++k) { sclSet(0); sleepUs(5); sclSet(1); sleepUs(5); }
                i2cStop();
            }
            // If MCU answers I2C liveness but INT never asserts for 8s, fall back to polling frames.
            if (!intPollMode && (now - lastIntLowMs > 8000)) {
                uint8_t val[4] = {0};
                if (regRead(1, 0x01, val, 1) > 0) {
                    intPollMode = true;
                    logLine("POGO: INT pin idle 8s but MCU alive -> polling frame mode\n");
                }
                lastIntLowMs = now;  // re-check every 8s if still unresponsive
            }
        }

        t970_pogo_stats[3] = (gPowered ? 1u : 0u) | (forceVdd ? 2u : 0u) | (intPollMode ? 4u : 0u) |
                             ((conn != 0 || forceVdd) ? 8u : 0u);

        bool doRead = false;
        if (intLevel == 0) { doRead = true; lastIntLowMs = now; }
        else if (intPollMode && forceVdd) {
            if (now - lastPollMs >= 25) { doRead = true; lastPollMs = now; }
        }
        if (doRead) {
            if (!readFrame(&lastHsMs, intPollMode ? 4000u : 1500u)) sleepMs(forceVdd ? 15 : 8);
        } else {
            if (forceVdd && (now - lastProbeMs) >= (gPowered ? 1500u : 400u)) {
                lastProbeMs = now;
                uint8_t val[4] = {0};
                if (regRead(1, 0x01, val, 1) < 0) {
                    // MCU not answering yet (unattached or booting): release any stale keys after repeated silence.
                    sleepMs(20);
                }
            }
            sleepMs(intPollMode ? 8 : (forceVdd ? 15 : 6));
        }
    }
}

}  // namespace

extern "C" IOService *t970_pogo_nub_create(int mode) {
    T970PogoNub *n = new T970PogoNub;
    if (!n) return nullptr;
    n->configureMode(mode);
    return n;
}

extern "C" int t970_pogo_hw_start(IOService *kbd, IOService *fn, IOService *mouse) {
    unsigned en = 1;
    if (PE_parse_boot_argn("t970-pogo", &en, sizeof(en)) && en == 0) {
        logLine("POGO: disabled by t970-pogo=0\n");
        return 0;
    }
    gNubKbd = OSDynamicCast(T970PogoNub, kbd);
    gNubFn = OSDynamicCast(T970PogoNub, fn);
    gNubMouse = OSDynamicCast(T970PogoNub, mouse);
    if (!gNubKbd || !gNubFn || !gNubMouse) {
        logLine("POGO: nub type mismatch, driver not started\n");
        return -1;
    }
    if (gNubKbd) gNubKbd->retain();
    if (gNubFn) gNubFn->retain();
    if (gNubMouse) gNubMouse->retain();
    if (!gSnapLock) gSnapLock = IOLockAlloc();
    if (!gSnapLock) return -2;
    memset(&gKbdSnap, 0, sizeof(gKbdSnap));
    memset(&gMouseAcc, 0, sizeof(gMouseAcc));
    memset(heldUsages, 0, sizeof(heldUsages));
    memset(gFnCounts, 0, sizeof(gFnCounts));
    thread_t th = nullptr;
    if (kernel_thread_start(pogoThread, nullptr, &th) != KERN_SUCCESS) return -3;
    thread_deallocate(th);
    return 1;
}
