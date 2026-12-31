// SPDX-License-Identifier: BSD-2-Clause-Patent
// Observe the existing source IOUserClient dispatch, without changing it or
// moving a signed vtable. Both callbacks run outside the client's IPC lock.
#include <IOKit/IOUserClient.h>
#include <IOKit/IOLib.h>
#include <pexpert/pexpert.h>
#include <sys/proc.h>
#include <kern/task.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <mach/mach_types.h>
#include <mach/vm_region.h>
#include <vm/vm_map.h>
#include <vm/vm_map_xnu.h>
#include <kdp/kdp_dyld.h>
#include "LegacyDisplayOffsets27.h"

extern "C" kern_return_t vm_map_region_recurse_64(
    vm_map_t map, vm_map_offset_ut *address, vm_map_size_ut *size,
    natural_t *nesting_depth, vm_region_submap_info_64_t info,
    mach_msg_type_number_t *count);

extern volatile uintptr_t native_legacy_object;
extern volatile uint32_t native_legacy_swap_validation_calls;
extern volatile uint32_t native_legacy_transfer_calls;
extern "C" unsigned native_legacy_vsync_report(char *, unsigned);
extern "C" bool native_legacy_external_client(IOUserClient *);

extern "C" void
native_legacy_display_sample27(const char *reason)
{
    const auto display = reinterpret_cast<const unsigned char *>(native_legacy_object);
    if (!display) return;
    const void *surface = nullptr, *current = nullptr, *head = nullptr, *vsync = nullptr;
    uint32_t width = 0, height = 0, requested = 0, powered = 0;
    memcpy(&surface, display + UKE_DISPLAY_DEFAULT_SURFACE, sizeof(surface));
    memcpy(&current, display + UKE_DISPLAY_CURRENT, sizeof(current));
    memcpy(&head, display + UKE_DISPLAY_HEAD, sizeof(head));
    memcpy(&vsync, display + UKE_DISPLAY_VSYNC_CLIENTS, sizeof(vsync));
    memcpy(&width, display + UKE_DISPLAY_WIDTH, sizeof(width));
    memcpy(&height, display + UKE_DISPLAY_HEIGHT, sizeof(height));
    memcpy(&requested, display + UKE_DISPLAY_REQUESTED, sizeof(requested));
    memcpy(&powered, display + UKE_DISPLAY_POWERED, sizeof(powered));
    // A concurrent sample is observational; pointers are never followed here.
    printf("UKE DISP state %s default=%p current=%p head=%p vsync=%p dims=%ux%u requested=%u powered=%u validate=%u transfer=%u\n",
        reason, surface, current, head, vsync, width, height,
        requested, powered, native_legacy_swap_validation_calls, native_legacy_transfer_calls);
    char text[160];
    native_legacy_vsync_report(text, sizeof(text));
    printf("UKE DISP %s\n", text);
}

namespace {
constexpr unsigned kClients = 16, kSelectors = 101, kBudget = 400;
struct ClientCounts {
    uintptr_t object;
    IOUserClient *held;
    uint32_t pid;
    uint32_t lastResult[kSelectors];
    uint32_t calls[kSelectors][2];
};
ClientCounts clients[kClients];
uint32_t printed;
bool enabled()
{
    // Do not cache a pre-BSD failure to parse the boot argument.
    unsigned value = 0;
    return PE_parse_boot_argn("uke-display-trace", &value, sizeof(value)) && value == 1;
}
uint64_t stripKernelPointer(uint64_t v)
{
    __asm__ volatile("xpacd %0" : "+r"(v));
    return v;
}
uint64_t stripCodePointer(uint64_t v)
{
    __asm__ volatile("xpaci %0" : "+r"(v));
    return v;
}

// --- Auto-link IOMFB type 7 (RelbufInfo) and deliver per-swap release info ---
// Only type 7 is linked: native register_slot210_impl for type 7 performs pure
// setAsyncReference64 + TAILQ insertion without the provider hardware side effects
// that type 5 linking triggers (provider vtable +0x958/+0xa28). RelbufInfo messages
// are emitted by the stock relbufinfo_notify_old sender for each real submitted
// swapID, exactly once on success (never double-releasing a drawable).

constexpr uint64_t kStaticProcSelfpid = 0xfffffff00ac1632cULL;
constexpr uint64_t kStaticRegSlot210 = 0xfffffff009d33d64ULL;
constexpr uint64_t kStaticRelbufInfo = 0xfffffff009d47240ULL;
constexpr uint64_t kTypeCbTableOffset = 0x5a54da20ULL;
constexpr size_t kScanChunk = 262144;
constexpr size_t kScanBufSize = kScanChunk;
constexpr size_t kScanOverlap = 4096;
constexpr unsigned kMaxSwapRecs = 512;

struct SwapRelRec {
    uint64_t submitAbs;
    uint32_t sid;
    uint32_t attempts;
    uint32_t state; // 0=free, 1=pending release, 2=released
};

SwapRelRec swapRecs[kMaxSwapRecs];
volatile uint32_t swapRecWrite;
volatile uint32_t lastAllocSwapId;
uint64_t alRegAddr, alRelAddr;
uint64_t foundHandle, boundUc, boundPort7;
uint64_t typeCb7;
bool type7LinkedByUs;
unsigned linkAttempts;
uint32_t relLogCount;
uint64_t prevRelbufTs;
volatile uint32_t workerStarted;
volatile uint32_t linkBusy;

uint64_t msToAbs(uint64_t ms)
{
    static uint64_t absPerMs = 0;
    if (!absPerMs) {
        const uint64_t t0 = mach_absolute_time();
        IOSleep(10);
        const uint64_t t1 = mach_absolute_time();
        absPerMs = (t1 > t0) ? ((t1 - t0) / 10) : 24000ULL;
        if (!absPerMs) absPerMs = 1;
    }
    return ms * absPerMs;
}

void recordSwapAllocated(uint32_t sid)
{
    if (!sid || sid >= 0x100000U) return;
    __atomic_store_n(&lastAllocSwapId, sid, __ATOMIC_RELEASE);
}

void recordSwapSubmitted()
{
    const uint32_t sid = __atomic_load_n(&lastAllocSwapId, __ATOMIC_ACQUIRE);
    if (!sid) return;
    for (unsigned i = 0; i < kMaxSwapRecs; ++i) {
        if (__atomic_load_n(&swapRecs[i].state, __ATOMIC_ACQUIRE) != 0 && swapRecs[i].sid == sid)
            return; // already queued or already released for this swapID
    }
    const uint32_t idx = __atomic_fetch_add(&swapRecWrite, 1u, __ATOMIC_RELAXED) % kMaxSwapRecs;
    __atomic_store_n(&swapRecs[idx].state, 0u, __ATOMIC_RELAXED);
    swapRecs[idx].sid = sid;
    swapRecs[idx].submitAbs = (uint64_t)mach_absolute_time();
    swapRecs[idx].attempts = 0;
    __atomic_store_n(&swapRecs[idx].state, 1u, __ATOMIC_RELEASE);
}

// PAC IA key, discriminator 0, matching the callee's pacibsp and user blraaz callers.
uint64_t callKernel4(uint64_t fn, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3)
{
    register uint64_t r0 __asm__("x0") = a0;
    register uint64_t r1 __asm__("x1") = a1;
    register uint64_t r2 __asm__("x2") = a2;
    register uint64_t r3 __asm__("x3") = a3;
    register uint64_t r8 __asm__("x8") = fn;
    __asm__ volatile(
        "sub sp, sp, #16\n"
        "str x30, [sp]\n"
        "mov x4, xzr\n"
        "paciza x8\n"
        "blraaz x8\n"
        "ldr x30, [sp]\n"
        "add sp, sp, #16\n"
        : "+r"(r0), "+r"(r1), "+r"(r2), "+r"(r3), "+r"(r8)
        :
        : "x4", "x9", "x10", "x16", "x17", "memory", "cc");
    return r0;
}

bool readUser(vm_map_t map, uint64_t addr, void *dst, size_t bytes)
{
    return vm_map_read_user(map, (vm_map_offset_ut)addr, dst, (vm_size_ut)bytes) == KERN_SUCCESS;
}

__attribute__((unused)) bool plausibleUserPtr(uint64_t p)
{
    return p >= 0x10000ULL && p < 0x10000000000ULL && (p & 7) == 0;
}

bool containsText(const char *hay, const char *needle)
{
    const size_t n = strlen(needle);
    for (size_t i = 0; i + n <= 128; ++i)
        if (memcmp(hay + i, needle, n) == 0) return true;
    return false;
}

uint64_t findIomfbBase(vm_map_t map, task_t task)
{
    const mach_vm_address_t infoAddr = task_get_all_image_info_addr(task);
    if (!infoAddr) return 0;
    struct user64_dyld_all_image_infos info = {};
    if (!readUser(map, (uint64_t)infoAddr, &info, sizeof(info))) return 0;
    uint32_t count = info.infoArrayCount;
    if (!count || count > 8192 || !info.infoArray) return 0;
    struct user64_dyld_image_info batch[32];
    for (uint32_t first = 0; first < count; first += 32) {
        uint32_t n = count - first < 32 ? count - first : 32;
        const uint64_t addr = (uint64_t)info.infoArray + (uint64_t)first * sizeof(struct user64_dyld_image_info);
        if (!readUser(map, addr, batch, n * sizeof(struct user64_dyld_image_info))) continue;
        for (uint32_t i = 0; i < n; ++i) {
            const uint64_t pathAddr = (uint64_t)batch[i].imageFilePath;
            const uint64_t loadAddr = (uint64_t)batch[i].imageLoadAddress;
            if (!pathAddr || !loadAddr) continue;
            char path[136] = {};
            if (!readUser(map, pathAddr, path, 128)) continue;
            path[128] = 0;
            if (containsText(path, "IOMobileFramebuffer.framework/IOMobileFramebuffer")) {
                uint32_t magic = 0;
                if (readUser(map, loadAddr, &magic, sizeof(magic)) && magic == 0xfeedfacfU)
                    return loadAddr;
            }
        }
    }
    return 0;
}

struct ExecRange { uint64_t lo, hi; };

// True IOMFB handle struct layout (from tbl0/tbl4/tbl5/tbl6/tbl7 disassembly):
// for type t (0..7), E_t = H + 0x618 + t*0x40:
//   E_t + 0x00 (H+0x618+t*64) : ctx pointer
//   E_t + 0x08 (H+0x620+t*64) : semaphore / counter object
//   E_t + 0x38 (H+0x650+t*64) : paciza (IA key, ctx 0) signed callback fn ptr
// type7_cb calls H[0x810] via braaz only if non-zero; ctx passed in x4 is H[0x7d8].
bool isSignedExecCode(uint64_t ptr, const ExecRange *er, unsigned nExec)
{
    if ((ptr >> 48) == 0) return false; // PAC signature bits required
    const uint64_t va = ptr & 0x0000ffffffffffffULL;
    if (!va || (va & 3ULL)) return false;
    unsigned lo = 0, hi = nExec;
    while (lo < hi) {
        const unsigned mid = (lo + hi) >> 1;
        if (va < er[mid].lo) hi = mid;
        else if (va >= er[mid].hi) lo = mid + 1;
        else return true;
    }
    return false;
}

uint64_t scanForHandle(vm_map_t map, const uint64_t kport[8])
{
    ExecRange *er = static_cast<ExecRange *>(IOMalloc(4096 * sizeof(ExecRange)));
    unsigned char *buf = static_cast<unsigned char *>(IOMalloc(kScanBufSize));
    if (!er || !buf) {
        if (er) IOFree(er, 4096 * sizeof(ExecRange));
        if (buf) IOFree(buf, kScanBufSize);
        return 0;
    }
    unsigned nExec = 0;
    uint64_t ecursor = 0;
    for (;;) {
        vm_map_offset_ut addr = (vm_map_offset_ut)ecursor;
        vm_map_size_ut size = 0;
        natural_t depth = 0;
        vm_region_submap_info_data_64_t info = {};
        mach_msg_type_number_t count = VM_REGION_SUBMAP_INFO_V2_COUNT_64;
        if (vm_map_region_recurse_64(map, &addr, &size, &depth,
                (vm_region_submap_info_64_t)&info, &count) != KERN_SUCCESS) break;
        if (!size) break;
        const uint64_t base = (uint64_t)addr;
        ecursor = base + (uint64_t)size;
        if (ecursor < base || base >= 0x10000000000ULL) break;
        if ((info.protection & VM_PROT_EXECUTE) && nExec < 4096) {
            er[nExec].lo = base;
            er[nExec].hi = ecursor;
            ++nExec;
        }
    }
    for (unsigned i = 1; i < nExec; ++i) {
        ExecRange key = er[i];
        int j = (int)i - 1;
        while (j >= 0 && er[j].lo > key.lo) { er[j + 1] = er[j]; --j; }
        er[j + 1] = key;
    }
    unsigned mExec = 0;
    for (unsigned i = 0; i < nExec; ++i) {
        if (mExec && er[i].lo <= er[mExec - 1].hi) {
            if (er[i].hi > er[mExec - 1].hi) er[mExec - 1].hi = er[i].hi;
        } else {
            er[mExec++] = er[i];
        }
    }

    uint64_t cands[256];
    unsigned scores[256], nsigs[256];
    unsigned candCount = 0;
    uint64_t cursor = 0, scanned = 0;
    const uint64_t maxScan = 2ULL * 1024 * 1024 * 1024;
    for (;;) {
        vm_map_offset_ut addr = (vm_map_offset_ut)cursor;
        vm_map_size_ut size = 0;
        natural_t depth = 0;
        vm_region_submap_info_data_64_t info = {};
        mach_msg_type_number_t count = VM_REGION_SUBMAP_INFO_V2_COUNT_64;
        if (vm_map_region_recurse_64(map, &addr, &size, &depth,
                (vm_region_submap_info_64_t)&info, &count) != KERN_SUCCESS) break;
        if (!size) break;
        const uint64_t base = (uint64_t)addr;
        cursor = base + (uint64_t)size;
        if (cursor < base) break;
        if (info.is_submap) continue;
        if ((info.protection & (VM_PROT_READ | VM_PROT_WRITE)) != (VM_PROT_READ | VM_PROT_WRITE)) continue;
        if (base >= 0x10000000000ULL || size < 0x1000) continue;
        const uint64_t step = kScanChunk - kScanOverlap;
        for (uint64_t off = 0; off < (uint64_t)size; off += step) {
            uint64_t len64 = (uint64_t)size - off;
            if (len64 > kScanBufSize) len64 = kScanBufSize;
            if (!readUser(map, base + off, buf, (size_t)len64)) continue;
            scanned += len64;
            const size_t len = (size_t)len64;
            if (len < 0x820) continue;
            size_t scanEnd = len - 0x820;
            if (off + (uint64_t)len < (uint64_t)size && len > kScanOverlap)
                scanEnd -= kScanOverlap;
            for (size_t pos = 0; pos <= scanEnd; pos += 8) {
                unsigned char *p = buf + pos;
                uint64_t cb7raw = 0;
                memcpy(&cb7raw, p + 0x810, sizeof(cb7raw));
                if (cb7raw && !isSignedExecCode(cb7raw, er, mExec)) continue;
                unsigned nSig = 0;
                for (unsigned t = 0; t < 8; ++t) {
                    uint64_t cb = 0;
                    memcpy(&cb, p + 0x650 + t * 64, sizeof(cb));
                    if (isSignedExecCode(cb, er, mExec)) ++nSig;
                }
                if (nSig < 4) continue;
                unsigned portMatch = 0;
                for (unsigned t = 0; t < 8; ++t) {
                    if (t == 3) continue;
                    uint64_t uobj = 0;
                    memcpy(&uobj, p + 0x620 + t * 64, sizeof(uobj));
                    if ((uobj != 0) == (kport[t] != 0)) ++portMatch;
                }
                const unsigned score = nSig * 16U + portMatch;
                const uint64_t cand = base + off + (uint64_t)pos;
                bool dup = false;
                for (unsigned c = 0; c < candCount; ++c)
                    if (cands[c] == cand) { if (scores[c] < score) { scores[c] = score; nsigs[c] = nSig; } dup = true; break; }
                if (dup) continue;
                if (candCount < 256) {
                    cands[candCount] = cand;
                    scores[candCount] = score;
                    nsigs[candCount] = nSig;
                    ++candCount;
                }
            }
            if (off + (uint64_t)len >= (uint64_t)size) break;
        }
        if (scanned >= maxScan) break;
    }
    uint64_t best = 0;
    unsigned bestScore = 0, bestCount = 0, bestNsig = 0;
    unsigned printed = 0;
    for (unsigned c = 0; c < candCount; ++c) {
        uint64_t cb7 = 0, ctx7 = 0, obj7 = 0;
        readUser(map, cands[c] + 0x810, &cb7, 8);
        readUser(map, cands[c] + 0x7d8, &ctx7, 8);
        readUser(map, cands[c] + 0x7e0, &obj7, 8);
        if (printed < 16 || scores[c] >= bestScore) {
            printf("UKE ALINK cand H=%llx score=%u nsig=%u cb7=%llx ctx7=%llx obj7=%llx\n",
                (unsigned long long)cands[c], scores[c], nsigs[c],
                (unsigned long long)cb7, (unsigned long long)ctx7, (unsigned long long)obj7);
            ++printed;
        }
        if (scores[c] > bestScore) {
            bestScore = scores[c];
            bestNsig = nsigs[c];
            best = cands[c];
            bestCount = 1;
        } else if (scores[c] == bestScore) {
            ++bestCount;
        }
    }
    printf("UKE ALINK scan cands=%u execRanges=%u bestScore=%u bestCount=%u bestNsig=%u first=%llx scanned=%lluMB\n",
        candCount, mExec, bestScore, bestCount, bestNsig, (unsigned long long)best,
        (unsigned long long)(scanned / 1048576ULL));
    IOFree(buf, kScanBufSize);
    IOFree(er, 4096 * sizeof(ExecRange));
    return (bestCount == 1 && best != 0) ? best : 0;
}

void autoLinkStep()
{
    uint32_t expectedBusy = 0;
    if (!__atomic_compare_exchange_n(&linkBusy, &expectedBusy, 1u, false, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED))
        return;
    for (auto &row : clients) {
        if (!row.held || !__atomic_load_n(&row.object, __ATOMIC_RELAXED)) continue;
        if (native_legacy_external_client(row.held)) continue;
        unsigned char *ucp = reinterpret_cast<unsigned char *>(row.held);
        uint64_t kport[8] = {};
        uint8_t linked[8] = {};
        for (unsigned t = 0; t < 8; ++t) {
            memcpy(&kport[t], ucp + 0x110 + t * 0xb0, 8);
            memcpy(&linked[t], ucp + 0x110 + t * 0xb0 + 0x7c, 1);
        }
        if (!kport[7]) continue; // backboardd has not set type 7 port yet

        const uint64_t display = static_cast<uint64_t>(native_legacy_object);
        if (!display) break;
        const uintptr_t ucAddr = reinterpret_cast<uintptr_t>(row.held);
        if (boundUc != ucAddr || boundPort7 != kport[7]) {
            boundUc = ucAddr;
            boundPort7 = kport[7];
            foundHandle = 0;
            type7LinkedByUs = false;
            linkAttempts = 0;
            typeCb7 = 0;
        }

        uint64_t slide = stripCodePointer(reinterpret_cast<uintptr_t>(&proc_selfpid)) - kStaticProcSelfpid;
        alRegAddr = kStaticRegSlot210 + slide;
        alRelAddr = kStaticRelbufInfo + slide;
        uint32_t w1 = 0, w2 = 0;
        memcpy(&w1, reinterpret_cast<const void *>(alRegAddr), 4);
        memcpy(&w2, reinterpret_cast<const void *>(alRelAddr), 4);
        const bool ok1 = (w1 == 0xd503237fU || w1 == 0xd503233fU || w1 == 0xd503245fU || w1 == 0xd503201fU);
        const bool ok2 = (w2 == 0xd503237fU || w2 == 0xd503233fU || w2 == 0xd503245fU || w2 == 0xd503201fU);
        if (!ok1 || !ok2) {
            printf("UKE ALINK bad kernel fn sig %x/%x\n", w1, w2);
            break;
        }

        if (linked[7]) {
            if (!type7LinkedByUs)
                printf("UKE ALINK type7 already linked by user\n");
            type7LinkedByUs = true;
            break;
        }
        type7LinkedByUs = false;

        if (!foundHandle) {
            ++linkAttempts;
            task_t task = nullptr;
            memcpy(&task, ucp + 0xe8, sizeof(task));
            if (!task) break;
            vm_map_t map = get_task_map_reference(task);
            if (!map) break;
            const uint64_t iomfb = findIomfbBase(map, task);
            uint64_t tbl[8] = {};
            if (iomfb) readUser(map, iomfb + kTypeCbTableOffset, tbl, sizeof(tbl));
            uint64_t h = 0;
            // PAC bits sit above bit 39 in these user-space code pointers; the
            // load base itself is only 4 KiB aligned, so compare offsets from
            // iomfb after stripping PAC rather than masking low page bits.
            const uint64_t cb7va = tbl[7] & 0xffffffffffULL;
            const uint64_t cb5va = tbl[5] & 0xffffffffffULL;
            if (iomfb && tbl[7] && tbl[5] && cb7va >= iomfb && (cb7va - iomfb) == 0x1aecULL &&
                cb5va >= iomfb && (cb5va - iomfb) == 0x2c6d4ULL) {
                h = scanForHandle(map, kport);
            }
            vm_map_deallocate(map);
            if (!h) {
                if (linkAttempts <= 10 || (linkAttempts % 10U) == 0U)
                    printf("UKE ALINK link7 unresolved attempt=%u iomfb=%llx t5cb=%llx t7cb=%llx\n",
                        linkAttempts, (unsigned long long)iomfb,
                        (unsigned long long)tbl[5], (unsigned long long)tbl[7]);
                break;
            }
            foundHandle = h;
            typeCb7 = tbl[7];
            printf("UKE ALINK resolved H=%llx iomfb=%llx t7cb=%llx\n",
                (unsigned long long)foundHandle, (unsigned long long)iomfb,
                (unsigned long long)typeCb7);
        }

        uint64_t cb7 = 0, ctx7 = 0;
        // Diagnostic only: read [H+0x810] and [H+0x7d8] if map still accessible.
        task_t task = nullptr;
        memcpy(&task, ucp + 0xe8, sizeof(task));
        if (task) {
            vm_map_t map = get_task_map_reference(task);
            if (map) {
                readUser(map, foundHandle + 0x810, &cb7, 8);
                readUser(map, foundHandle + 0x7d8, &ctx7, 8);
                vm_map_deallocate(map);
            }
        }
        const uint64_t ret = callKernel4(alRegAddr, reinterpret_cast<uintptr_t>(row.held),
            typeCb7, foundHandle, 7);
        uint8_t nowLinked = 0;
        uint64_t tq7 = 0;
        memcpy(&nowLinked, ucp + 0x110 + 7 * 0xb0 + 0x7c, 1);
        memcpy(&tq7, reinterpret_cast<const void *>(display + 0x1828), 8);
        type7LinkedByUs = (nowLinked == 1 && tq7 != 0);
        printf("UKE ALINK link7 ret=%x linked=%u tq7=%llx cb7=%llx ctx7=%llx\n",
            (unsigned)ret, (unsigned)nowLinked, (unsigned long long)tq7,
            (unsigned long long)cb7, (unsigned long long)ctx7);
        break; // one display connection per pass
    }
    __atomic_store_n(&linkBusy, 0u, __ATOMIC_RELEASE);
}

void flushPendingRelbuf()
{
    const uint64_t display = static_cast<uint64_t>(native_legacy_object);
    if (!display || !alRelAddr) return;
    // Verify our type 7 node is still linked and TAILQ non-empty before sending.
    if (boundUc) {
        uint8_t l7 = 0;
        memcpy(&l7, reinterpret_cast<const void *>(boundUc + 0x110 + 7 * 0xb0 + 0x7c), 1);
        uint64_t tq7 = 0;
        memcpy(&tq7, reinterpret_cast<const void *>(display + 0x1828), 8);
        if (!l7 || !tq7) {
            if (type7LinkedByUs)
                printf("UKE ALINK type7 link lost l7=%u tq7=%llx\n", (unsigned)l7, (unsigned long long)tq7);
            type7LinkedByUs = false;
        }
    }
    if (!type7LinkedByUs) return;
    const uint64_t now = (uint64_t)mach_absolute_time();
    const uint64_t minAge = msToAbs(20);
    for (unsigned i = 0; i < kMaxSwapRecs; ++i) {
        if (__atomic_load_n(&swapRecs[i].state, __ATOMIC_ACQUIRE) != 1) continue;
        const uint64_t sub = swapRecs[i].submitAbs;
        const uint64_t age = now > sub ? now - sub : 0;
        if (age < minAge) continue;
        const uint32_t sid = swapRecs[i].sid;
        uint64_t dur = prevRelbufTs && now > prevRelbufTs ? now - prevRelbufTs : 0;
        if (!dur) dur = msToAbs(8);
        const uint64_t ret = callKernel4(alRelAddr, display, sid, now, dur);
        if (ret == 0) {
            prevRelbufTs = now;
            __atomic_store_n(&swapRecs[i].state, 2u, __ATOMIC_RELEASE);
            const uint32_t n = ++relLogCount;
            if (n <= 48 || (n % 32) == 0)
                printf("UKE ALINK relbuf ok n=%u sid=%u dur=%llx\n", n, sid, (unsigned long long)dur);
        } else {
            swapRecs[i].attempts++;
            // Push submitAbs into the future by 180ms so next retry is ~200ms out.
            swapRecs[i].submitAbs = now + msToAbs(180);
            if (swapRecs[i].attempts <= 5 || (swapRecs[i].attempts % 20) == 0)
                printf("UKE ALINK relbuf fail sid=%u att=%u ret=%x\n", sid, swapRecs[i].attempts, (unsigned)ret);
        }
    }
}
} // namespace

extern "C" void
native_legacy_method_trace(IOUserClient *client, uint32_t selector,
    const IOExternalMethodArguments *args, uint32_t result, unsigned phase)
{
    if (selector >= kSelectors || phase > 1 || !client ||
        !client->metaCast("IOMobileFramebufferUserClient")) return;
    const bool external=native_legacy_external_client(client);
    if (!external) {
        if (selector == 4 && phase == 1 && !result && args && args->scalarOutput && args->scalarOutputCount >= 1)
            recordSwapAllocated((uint32_t)args->scalarOutput[0]);
        if (selector == 5 && phase == 1 && !result)
            recordSwapSubmitted();
    }
    if (!external && !enabled())return;
    ClientCounts *counts = nullptr;
    const auto object = reinterpret_cast<uintptr_t>(client);
    for (auto &row : clients) {
        auto at = __atomic_load_n(&row.object, __ATOMIC_RELAXED);
        if (!at) __atomic_compare_exchange_n(&row.object, &at, object, false,
            __ATOMIC_RELAXED, __ATOMIC_RELAXED);
        if (__atomic_load_n(&row.object, __ATOMIC_RELAXED) == object) {
            counts = &row;
            break;
        }
    }
    if (!counts) return;
    if (!counts->held) { client->retain(); counts->held = client; }
    counts->pid = (uint32_t)proc_selfpid();
    if (phase == 1) __atomic_store_n(&counts->lastResult[selector], result, __ATOMIC_RELAXED);
    const unsigned count = __atomic_fetch_add(&counts->calls[selector][phase], 1u, __ATOMIC_RELAXED);
    // Keep each notification type's registration and enough swap submits to see past frame 4.
    const unsigned limit = selector == 72 ? 24 : (selector == 5 ? 32 : 2);
    if (count >= limit || __atomic_fetch_add(&printed, 1u, __ATOMIC_RELAXED) >= kBudget) return;
    uint64_t input[3] = {}, output = 0;
    if (args && args->scalarInput) {
        unsigned n = args->scalarInputCount;
        if (n > 3) n = 3;
        memcpy(input, args->scalarInput, n * sizeof(input[0]));
    }
    if (phase && !result && args && args->scalarOutput && args->scalarOutputCount)
        output = args->scalarOutput[0];
    printf("UKE DISP call pid=%d client=%p external=%u sel=%u %s result=%x scalars=%u/%u struct=%u/%u desc=%u/%u in=%llx,%llx,%llx out=%llx\n",
        proc_selfpid(), client, external, selector, phase ? "return" : "enter", result,
        args ? args->scalarInputCount : 0, args ? args->scalarOutputCount : 0,
        args ? args->structureInputSize : 0, args ? args->structureOutputSize : 0,
        args && args->structureInputDescriptor ? 1u : 0u,
        args && args->structureOutputDescriptor ? 1u : 0u,
        input[0], input[1], input[2], output);
    if (!external && phase && (selector == 3 || selector == 4 || selector == 5 || selector == 6 || selector == 72))
        native_legacy_display_sample27("method-return");
}

static void alRelbufWorker(void *arg, wait_result_t)
{
    (void)arg;
    (void)msToAbs(20);
    unsigned tick = 0;
    for (;;) {
        IOSleep(20);
        ++tick;
        flushPendingRelbuf();
        // Heavy handle scan every 2s until found; link retry every 500ms once H known.
        const unsigned period = foundHandle ? 25U : 100U;
        if (!type7LinkedByUs && (tick % period == 0U || tick == 25U)) {
            autoLinkStep();
        }
    }
}

extern "C" void
native_legacy_trace_stats(void)
{
    const auto display = reinterpret_cast<const unsigned char *>(native_legacy_object);
    if (display) {
        uint32_t expectedWorker = 0;
        if (__atomic_compare_exchange_n(&workerStarted, &expectedWorker, 1u, false, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) {
            thread_t th = nullptr;
            if (kernel_thread_start(alRelbufWorker, nullptr, &th) != KERN_SUCCESS) {
                __atomic_store_n(&workerStarted, 0u, __ATOMIC_RELEASE);
                printf("UKE ALINK worker start failed\n");
            } else {
                printf("UKE ALINK worker started\n");
            }
        }
        char line[512];
        int pos = snprintf(line, sizeof(line), "UKE TL");
        for (unsigned t = 0; t < 8; ++t) {
            uint64_t head = 0;
            memcpy(&head, display + 0x17b8 + t * 16, sizeof(head));
            head = head ? stripKernelPointer(head) : 0;
            if (head && pos < (int)sizeof(line) - 32)
                pos += snprintf(line + pos, sizeof(line) - pos, " t%u=%llx", t, (unsigned long long)head);
        }
        printf("%s\n", line);
        uint64_t vt = 0, s304 = 0, s348 = 0;
        memcpy(&vt, reinterpret_cast<const void *>(native_legacy_object), sizeof(vt));
        // Stock kernel authenticates vtables with autda and discriminator 0xcda1
        // blended with the object address (e.g. completeCurrentSwap @0x9d3fe64).
        const uint64_t objAddr = reinterpret_cast<uintptr_t>(native_legacy_object);
        uint64_t vtAuth = vt;
        uint64_t salt = objAddr & 0x0000ffffffffffffULL;
        __asm__ volatile("movk %0, #0xcda1, lsl #48" : "+r"(salt));
        __asm__ volatile("autda %0, %1" : "+r"(vtAuth) : "r"(salt));
        if ((vtAuth >> 32) >= 0xfffffff0ULL && (vtAuth >> 32) <= 0xffffffffULL) {
            vt = vtAuth;
            uint64_t raw304 = 0, raw348 = 0;
            memcpy(&raw304, reinterpret_cast<const void *>(vt + 304 * 8), sizeof(raw304));
            memcpy(&raw348, reinterpret_cast<const void *>(vt + 348 * 8), sizeof(raw348));
            s304 = raw304 ? stripCodePointer(raw304) : 0;
            s348 = raw348 ? stripCodePointer(raw348) : 0;
        } else {
            vt = stripKernelPointer(vt);
        }
        printf("UKE VT fb=%p vt=%llx s304=%llx s348=%llx\n", (void *)display,
            (unsigned long long)vt, (unsigned long long)s304, (unsigned long long)s348);
        native_legacy_display_sample27("periodic");
    }
    for (auto &row : clients) {
        if (!__atomic_load_n(&row.object, __ATOMIC_RELAXED)) continue;
        char line[512];
        int pos = snprintf(line, sizeof(line), "UKE SEL pid=%u", row.pid);
        unsigned items = 0;
        for (unsigned s = 0; s < kSelectors; ++s) {
            uint32_t c0 = __atomic_load_n(&row.calls[s][0], __ATOMIC_RELAXED);
            uint32_t c1 = __atomic_load_n(&row.calls[s][1], __ATOMIC_RELAXED);
            if (!c0 && !c1) continue;
            uint32_t r = __atomic_load_n(&row.lastResult[s], __ATOMIC_RELAXED);
            int n = snprintf(line + pos, sizeof(line) - (size_t)pos, " %u:%u/%u/%x", s, c0, c1, r);
            if (n < 0 || pos + n >= (int)sizeof(line) - 8) {
                printf("%s\n", line);
                pos = snprintf(line, sizeof(line), "UKE SEL2 pid=%u", row.pid);
            } else pos += n;
            if (++items % 10 == 0 && pos < (int)sizeof(line) - 40) {
                printf("%s\n", line);
                pos = snprintf(line, sizeof(line), "UKE SEL2 pid=%u", row.pid);
            }
        }
        if (items) printf("%s\n", line);
        auto uc = reinterpret_cast<const unsigned char *>(row.held);
        if (uc) {
            for (unsigned t = 0; t < 8; ++t) {
                const unsigned char *slot = uc + 0x110 + t * 0xb0;
                uint64_t port = 0;
                uint32_t ref = 0;
                uint8_t linked = 0;
                memcpy(&port, slot, sizeof(port));
                memcpy(&ref, slot + 0x90, sizeof(ref));
                memcpy(&linked, slot + 0x7c, sizeof(linked));
                if (port || linked)
                    printf("UKE NPORT pid=%u type=%u port=%llx ref=%x linked=%u\n",
                        row.pid, t, (unsigned long long)(port ? stripKernelPointer(port) : 0), ref, (unsigned)linked);
            }
        }
    }
}
