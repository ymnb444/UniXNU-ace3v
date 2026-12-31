// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C helper compiled with XNU's own kernel C flags (MACH_KERNEL_PRIVATE native in C),
// so C++ probe stays free of IOKit/MACH_KERNEL_PRIVATE header conflicts.
#ifndef MACH_KERNEL_PRIVATE
#define MACH_KERNEL_PRIVATE 1
#endif
#include <kern/task.h>
#include <kern/thread.h>
#include <kern/queue.h>
#include <vm/vm_map.h>
#include <vm/vm_map_internal.h>
#include <string.h>

static inline uint64_t ukeStripKernelPtr(uint64_t v) {
    __asm__ volatile("xpacd %0" : "+r"(v));
    return v;
}
static inline uint64_t ukeStripCodePtr(uint64_t v) {
    __asm__ volatile("xpaci %0" : "+r"(v));
    return v;
}

unsigned ukeProbeThreadWaits(void *task_ptr, unsigned long long *ids, unsigned long long *wes, int *wrs,
                             unsigned long long *upcs, unsigned long long *bts, unsigned stride, unsigned maxn) {
    task_t t = (task_t)task_ptr;
    unsigned n = 0;
    if (!t || maxn == 0 || stride < 12) return 0;
    task_lock(t);
    thread_t th = (thread_t)queue_first(&t->threads);
    while (!queue_end(&t->threads, (queue_entry_t)th) && n < maxn) {
        ids[n] = th->thread_id;
        wes[n] = (unsigned long long)th->wait_event;
        wrs[n] = (int)th->wait_result;
        upcs[n] = 0;
        unsigned long long *out = &bts[n * stride];
        for (unsigned j = 0; j < stride; ++j) out[j] = 0;

        thread_kernel_state_t ks = thread_get_kernel_state(th);
        if (ks) {
            uint64_t klr = ukeStripCodePtr((uint64_t)ks->machine.ss.lr);
            out[0] = klr;
        }
        out[1] = ukeStripCodePtr((uint64_t)(uintptr_t)th->continuation);
        out[2] = (uint64_t)(unsigned)th->state;
        out[5] = (uint64_t)(uintptr_t)th->parameter;

        arm_saved_state_t *upcb = th->machine.upcb;
        if (upcb) {
            uint64_t upc = (uint64_t)upcb->ss_64.pc;
            uint64_t ulr = (uint64_t)upcb->ss_64.lr;
            upcs[n] = upc;
            out[3] = ulr & 0x0000ffffffffffffULL;
            out[4] = (uint64_t)upcb->ss_64.x[16];
        }

        uint64_t base = ukeStripKernelPtr((uint64_t)th->kernel_stack);
        void *ksp = th->machine.kstackptr;
        if (ks && base) {
            uint64_t sp = ukeStripKernelPtr((uint64_t)ks->machine.ss.sp);
            uint64_t fp = ukeStripKernelPtr((uint64_t)ks->machine.ss.fp);
            uint64_t top = ksp ? ukeStripKernelPtr((uint64_t)(uintptr_t)ksp) : (base + 0x4000);
            if (top > base + 0x8000) top = base + 0x8000;
            uint64_t lo = (base > sp) ? base : sp;
            if (lo < base + 64) lo = base + 64;
            if (lo < base + 0x100) lo = base + 0x100;
            for (unsigned j = 6; j < stride; ++j) {
                if (fp < lo || fp + 16 > top || fp - lo > 0x10000 || (fp & 15)) break;
                uint64_t prev = ukeStripKernelPtr(*(const uint64_t *)(uintptr_t)fp);
                uint64_t ret = ukeStripCodePtr(*(const uint64_t *)(uintptr_t)(fp + 8));
                out[j] = ret;
                if (prev <= fp || prev - fp > 0x4000) break;
                fp = prev;
            }
        }
        n++;
        th = (thread_t)queue_next((queue_entry_t)&th->task_threads);
    }
    task_unlock(t);
    return n;
}

static inline uint64_t ukeMaskUserPtr(uint64_t v) {
    return v & 0x0000007fffffffffULL;
}

static int ukeCopyUserBytes(vm_map_t map, uint64_t uaddr, void *dst, size_t len) {
    if (!map || len == 0) return -1;
    vm_map_copy_t copy = VM_MAP_COPY_NULL;
    kern_return_t kr = vm_map_copyin_internal(map, uaddr, len, 0, &copy);
    if (kr != KERN_SUCCESS || !copy || copy->type != VM_MAP_COPY_KERNEL_BUFFER) {
        if (copy) vm_map_copy_discard(copy);
        return -1;
    }
    memcpy(dst, copy->cpy_kdata, len);
    vm_map_copy_discard(copy);
    return 0;
}

// Snapshot registers under task_lock, then read user memory outside task_lock so
// page-in / COW sleeps can never deadlock against the task lock.
// ustride must be >= 16: slots 0..7 = FP-chain return addresses, 8..15 = stack-scan code addrs.
unsigned ukeProbeUserStacks(void *task_ptr, unsigned long long *ids, unsigned long long *fps,
                            unsigned long long *sps, unsigned long long *pcs, unsigned long long *lrs,
                            unsigned long long *uout, unsigned ustride, unsigned maxn) {
    task_t t = (task_t)task_ptr;
    if (!t || maxn == 0 || ustride < 16 || !ids || !uout) return 0;
    static unsigned long long snap_fp[64], snap_sp[64], snap_pc[64], snap_lr[64], snap_id[64];
    unsigned cap = maxn > 64 ? 64 : maxn;
    unsigned n = 0;

    task_lock(t);
    vm_map_t map = t->map;
    thread_t th = (thread_t)queue_first(&t->threads);
    while (!queue_end(&t->threads, (queue_entry_t)th) && n < cap) {
        snap_id[n] = th->thread_id;
        snap_fp[n] = snap_sp[n] = snap_pc[n] = snap_lr[n] = 0;
        arm_saved_state_t *upcb = th->machine.upcb;
        if (upcb) {
            snap_pc[n] = ukeMaskUserPtr((uint64_t)upcb->ss_64.pc);
            snap_lr[n] = ukeMaskUserPtr((uint64_t)upcb->ss_64.lr);
            snap_fp[n] = ukeMaskUserPtr((uint64_t)upcb->ss_64.fp);
            snap_sp[n] = ukeMaskUserPtr((uint64_t)upcb->ss_64.sp);
        }
        n++;
        th = (thread_t)queue_next((queue_entry_t)&th->task_threads);
    }
    task_unlock(t);

    if (!map) return 0;

    for (unsigned i = 0; i < n; ++i) {
        ids[i] = snap_id[i];
        fps[i] = snap_fp[i];
        sps[i] = snap_sp[i];
        pcs[i] = snap_pc[i];
        lrs[i] = snap_lr[i];
        unsigned long long *out = &uout[i * ustride];
        for (unsigned j = 0; j < ustride; ++j) out[j] = 0;

        // 1. Walk user frame pointer chain (up to 8 frames).
        uint64_t fp = snap_fp[i];
        for (unsigned k = 0; k < 8 && fp; ++k) {
            if (fp < 0x100000000ULL || fp >= 0x10000000000ULL || (fp & 7)) break;
            uint64_t pair[2] = {0, 0};
            if (ukeCopyUserBytes(map, fp, pair, sizeof(pair)) != 0) break;
            uint64_t prev = ukeMaskUserPtr(pair[0]);
            uint64_t ret = ukeMaskUserPtr(pair[1]);
            if (ret >= 0x100000000ULL && ret < 0x10000000000ULL) {
                out[k] = ret;
            }
            if (prev <= fp || prev - fp > 0x10000ULL) break;
            fp = prev;
        }

        // 2. Scan stack words for shared-cache-like code pointers (dedup against out[0..15]).
        uint64_t sp = snap_sp[i];
        unsigned filled = 0;
        if (sp >= 0x100000000ULL && sp < 0x10000000000ULL) {
            for (unsigned chunk = 0; chunk < 2 && filled < 8; ++chunk) {
                uint64_t buf[256]; // 2048 bytes
                uint64_t base = (sp & ~7ULL) + chunk * 2048ULL;
                if (ukeCopyUserBytes(map, base, buf, sizeof(buf)) != 0) continue;
                for (unsigned w = 0; w < 256 && filled < 8; ++w) {
                    uint64_t cand = ukeMaskUserPtr(buf[w]);
                    // Shared cache / dyld code region typically 0x180000000..0x800000000.
                    if (cand < 0x180000000ULL || cand >= 0x800000000ULL) continue;
                    if ((cand & 3) != 0) continue; // arm64 instructions are 4-byte aligned
                    int dup = 0;
                    for (unsigned d = 0; d < 16; ++d) {
                        if (out[d] == cand) { dup = 1; break; }
                    }
                    if (dup) continue;
                    out[8 + filled] = cand;
                    filled++;
                }
            }
        }
    }
    return n;
}
