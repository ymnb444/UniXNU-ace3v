// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C helper compiled with XNU's own kernel C flags (MACH_KERNEL_PRIVATE native in C),
// so C++ probe stays free of IOKit/MACH_KERNEL_PRIVATE header conflicts.
#ifndef MACH_KERNEL_PRIVATE
#define MACH_KERNEL_PRIVATE 1
#endif
#include <kern/task.h>
#include <kern/thread.h>
#include <kern/queue.h>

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
