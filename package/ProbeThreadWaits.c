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
    if (!t || maxn == 0 || stride == 0) return 0;
    task_lock(t);
    thread_t th = (thread_t)queue_first(&t->threads);
    while (!queue_end(&t->threads, (queue_entry_t)th) && n < maxn) {
        ids[n] = th->thread_id;
        wes[n] = (unsigned long long)th->wait_event;
        wrs[n] = (int)th->wait_result;
        upcs[n] = 0;
        for (unsigned j = 0; j < stride; ++j) bts[n * stride + j] = 0;
        arm_saved_state_t *upcb = th->machine.upcb;
        if (upcb) upcs[n] = (unsigned long long)upcb->ss_64.pc;
        void *ksp = th->machine.kstackptr;
        if (ksp) {
            thread_kernel_state_t ks = thread_get_kernel_state(th);
            uint64_t sp = ukeStripKernelPtr((uint64_t)ks->machine.ss.sp);
            uint64_t top = ukeStripKernelPtr((uint64_t)(uintptr_t)ksp);
            uint64_t fp = ukeStripKernelPtr((uint64_t)ks->machine.ss.fp);
            uint64_t base = ukeStripKernelPtr((uint64_t)th->kernel_stack);
            bts[n * stride + 0] = ukeStripCodePtr((uint64_t)ks->machine.ss.lr);
            /* Bound every dereference inside [max(base,sp), kstackptr): mapped kernel stack only. */
            uint64_t lo = (base && base > sp) ? base : sp;
            for (unsigned j = 1; j < stride; ++j) {
                if (fp < lo || fp + 16 > top || fp - lo > 0x10000 || (fp & 15)) break;
                uint64_t prev = ukeStripKernelPtr(*(const uint64_t *)(uintptr_t)fp);
                uint64_t ret = ukeStripCodePtr(*(const uint64_t *)(uintptr_t)(fp + 8));
                bts[n * stride + j] = ret;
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
