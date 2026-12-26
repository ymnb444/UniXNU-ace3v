// SPDX-License-Identifier: BSD-2-Clause-Patent
// Minimal compatibility header for the USB/DP board glue.
//
// The full NativeExternalDisplay backend belongs to the display bring-up and is not part
// of this tree. UkeUsbBoard.cpp only passes a NativeExternalDisplayLink descriptor to
// uke_dp_set_external_display(); the layout below matches the aggregate initializer and
// the DpDesktopScanout callbacks in UkeUsbBoard.cpp.
#ifndef NATIVE_EXTERNAL_DISPLAY_H
#define NATIVE_EXTERNAL_DISPLAY_H

#include <IOKit/IOReturn.h>
#include <IOKit/IOMemoryDescriptor.h>

struct NativeExternalScanoutRect {
    unsigned width;
    unsigned height;
    unsigned x;
    unsigned y;
};

struct NativeExternalDisplayLink {
    unsigned width, height, pixel;
    unsigned hfront, hsync, hback;
    unsigned vfront, vsync, vback;
    bool hlow, vlow;
    uint8_t edidFirst;
    unsigned edidLength;
    void *scanout;
    IOReturn (*acquire)(void *, void **, uint32_t *, uint32_t *);
    IOReturn (*submit)(void *);
    IOReturn (*poll)(void *);
    IOReturn (*submitSurface)(void *, IOMemoryDescriptor *, uint32_t, uint32_t, const NativeExternalScanoutRect &);
    IOReturn (*submitXr10)(void *, IOMemoryDescriptor *, uint32_t, uint32_t, uint32_t, uint32_t, const NativeExternalScanoutRect &);
};

#endif
