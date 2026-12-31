// SPDX-License-Identifier: BSD-2-Clause-Patent
// Observe the existing source IOUserClient dispatch, without changing it or
// moving a signed vtable. Both callbacks run outside the client's IPC lock.
#include <IOKit/IOUserClient.h>
#include <IOKit/IOLib.h>
#include <pexpert/pexpert.h>
#include <sys/proc.h>
#include "LegacyDisplayOffsets27.h"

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
}

extern "C" void
native_legacy_method_trace(IOUserClient *client, uint32_t selector,
    const IOExternalMethodArguments *args, uint32_t result, unsigned phase)
{
    if (selector >= kSelectors || phase > 1 || !client ||
        !client->metaCast("IOMobileFramebufferUserClient")) return;
    const bool external=native_legacy_external_client(client);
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

extern "C" void
native_legacy_trace_stats(void)
{
    const auto display = reinterpret_cast<const unsigned char *>(native_legacy_object);
    if (display) {
        char line[512];
        int pos = snprintf(line, sizeof(line), "UKE TL");
        for (unsigned t = 0; t < 8; ++t) {
            uint64_t head = 0;
            memcpy(&head, display + 0x17c8 + t * 16, sizeof(head));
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
