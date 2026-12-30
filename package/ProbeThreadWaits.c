// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C helper compiled with XNU's own kernel C flags (MACH_KERNEL_PRIVATE native in C),
// so C++ probe stays free of IOKit/MACH_KERNEL_PRIVATE header conflicts.
#ifndef MACH_KERNEL_PRIVATE
#define MACH_KERNEL_PRIVATE 1
#endif
#include <kern/task.h>
#include <kern/thread.h>
#include <kern/queue.h>

unsigned ukeProbeThreadWaits(void *task_ptr, unsigned long long *ids, unsigned long long *wes, int *wrs, unsigned maxn) {
    task_t t = (task_t)task_ptr;
    unsigned n = 0;
    if (!t || maxn == 0) return 0;
    task_lock(t);
    thread_t th = (thread_t)queue_first(&t->threads);
    while (!queue_end(&t->threads, (queue_entry_t)th) && n < maxn) {
        ids[n] = th->thread_id;
        wes[n] = (unsigned long long)th->wait_event;
        wrs[n] = (int)th->wait_result;
        n++;
        th = (thread_t)queue_next((queue_entry_t)&th->task_threads);
    }
    task_unlock(t);
    return n;
}
