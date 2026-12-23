// SPDX-License-Identifier: BSD-2-Clause-Patent
// Authenticate the firmware's root-policy sidecar with a compiled-in owner key.
#include <IOKit/IOService.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOLib.h>
#include <libkern/c++/OSData.h>
#include <vm/vm_kern.h>
#include <vm/vm_map.h>
#include <vm/vm_kern_xnu.h>
#include <mach/mach_vm.h>
#include "verified_root.h"
#include "VerifiedBlockPolicy.h"
#include "OwnerBootIdentity.h"

extern "C" {
extern const uint8_t verified_root_key[];
extern const struct vr_crypto vr_xnu_crypto;
NativeVerifiedBlockPolicy verified_root_policies[16];
uint64_t verified_root_policy_count;
volatile uint32_t native_source_root_policy_failure_step;
volatile uint64_t native_source_root_policy_failure_a;
volatile uint64_t native_source_root_policy_failure_b;
}

static uint64_t read64(const uint8_t *p)
{
    uint64_t n = 0;
    for (unsigned i = 0; i != 8; ++i) n |= uint64_t(p[i]) << (i * 8);
    return n;
}

static uint64_t prefix32(const uint8_t *p)
{
    return (uint64_t(p[0]) << 24) | (uint64_t(p[1]) << 16) | (uint64_t(p[2]) << 8) | uint64_t(p[3]);
}

static bool root_policy_fail(uint32_t step, uint64_t a = 0, uint64_t b = 0)
{
    native_source_root_policy_failure_step = step;
    native_source_root_policy_failure_a = a;
    native_source_root_policy_failure_b = b;
    return false;
}

// Failure steps are stable diagnostics; keep them in sync with docs/PROGRESS.md.
//  1: /chosen/memory-map missing
//  2: RootPolicies property absent or not 16 bytes (a = length or 0)
//  3: handoff physical/length invalid (a = physical, b = length)
//  4: IOMemoryDescriptor allocation failed
//  5: IOMemoryMap allocation failed
//  6: kmem_alloc failed (a = kern_return_t, b = bytes)
//  7: mach_vm_protect failed (a = allocation, b = bytes)
//  8: VROOTB01 magic mismatch (a = first 8 bytes)
//  9: VROOTB01 version != 1 (a = version)
// 10: VROOTB01 total length mismatch (a = declared, b = actual)
// 11: policy count invalid (a = count, b = actual length)
// 20+i: entry i offset/size invalid (a = offset, b = size)
// 40+i: entry i signature/header verification failed (a = size, b = vr status)
// 60: policy count is not exactly two (a = count)
// 61+i: entry i signed-header SHA-256 pin mismatch (a/b = computed digest prefix)
// 70: policy entries do not fill the bundle (a = cursor, b = length)
// 71: /chosen missing
// 72: boot-manifest-hash absent or wrong length (a = present, b = length)
// 73: boot-manifest-hash content mismatch (a/b = actual prefix)
// 74: owner-boot-manifest-domain absent or wrong length (a = present, b = length)
// 75: owner-boot-manifest-domain content mismatch (a/b = actual prefix)
extern "C" bool native_source_root_policies_load(void)
{
    if (verified_root_policy_count) return true;
    IORegistryEntry *entry = IORegistryEntry::fromPath("/chosen/memory-map", gIODTPlane);
    if (!entry) return root_policy_fail(1);
    OSData *property = OSDynamicCast(OSData, entry->getProperty("RootPolicies"));
    uint64_t physical = 0, length = 0;
    if (property && property->getLength() == 16) {
        const auto *data = static_cast<const uint8_t *>(property->getBytesNoCopy());
        physical = read64(data);
        length = read64(data + 8);
    } else {
        entry->release();
        return root_policy_fail(2, property ? property->getLength() : 0);
    }
    entry->release();
    if (!physical || (physical & 4095) || length < 32 || length > 128ULL * 1024 * 1024 ||
        physical > UINT64_MAX - length) return root_policy_fail(3, physical, length);
    IOMemoryDescriptor *descriptor = IOMemoryDescriptor::withPhysicalAddress(physical, length, kIODirectionIn);
    if (!descriptor) return root_policy_fail(4, physical, length);
    IOMemoryMap *mapping = descriptor->map();
    if (!mapping) { descriptor->release(); return root_policy_fail(5, physical, length); }
    vm_offset_t allocation = 0;
    const vm_size_t allocationBytes = round_page(static_cast<vm_size_t>(length));
    const kern_return_t allocated = kmem_alloc(kernel_map, &allocation, allocationBytes,
        static_cast<kma_flags_t>(KMA_KOBJECT | KMA_DATA), VM_KERN_MEMORY_SECURITY);
    if (allocated == KERN_SUCCESS)
        memcpy(reinterpret_cast<void *>(allocation), reinterpret_cast<const void *>(mapping->getVirtualAddress()), length);
    mapping->release();
    descriptor->release();
    if (allocated != KERN_SUCCESS) return root_policy_fail(6, static_cast<uint64_t>(allocated), allocationBytes);
    // Protect the copied bytes before authenticating; later firmware or source
    // mappings cannot alter the data from which we publish policy pointers.
    if (mach_vm_protect(kernel_map, allocation, allocationBytes, TRUE, VM_PROT_READ) != KERN_SUCCESS)
        return root_policy_fail(7, allocation, allocationBytes);
    const auto *bytes = reinterpret_cast<const uint8_t *>(allocation);
    if (memcmp(bytes, "VROOTB01", 8)) return root_policy_fail(8, read64(bytes));
    if (read64(bytes + 8) != 1) return root_policy_fail(9, read64(bytes + 8));
    if (read64(bytes + 24) != length) return root_policy_fail(10, read64(bytes + 24), length);
    const uint64_t count = read64(bytes + 16);
    if (!count || count > 16 || 32 + count * 16 > length) return root_policy_fail(11, count, length);
    uint64_t cursor = 32 + count * 16;
    for (uint64_t i = 0; i != count; ++i) {
        const uint64_t offset = read64(bytes + 32 + i * 16);
        const uint64_t size = read64(bytes + 40 + i * 16);
        if (offset != cursor || size < VR_HEADER_BYTES + VR_SIGNATURE_BYTES || size > length - cursor)
            return root_policy_fail(static_cast<uint32_t>(20 + i), offset, size);
        // A policy is either the whole envelope or only its signed header, whose hash table
        // is a userdata object that NativeUfs reads and checks against the signed digest.
        struct vr_view view = {};
        const bool headerOnly = size == VR_HEADER_BYTES + VR_SIGNATURE_BYTES;
        const int status = headerOnly ?
            vr_open_header(bytes + offset, size, verified_root_key, 1, &vr_xnu_crypto, &view) :
            vr_open(bytes + offset, size, verified_root_key, 1, &vr_xnu_crypto, &view);
        if (status != VR_OK)
            return root_policy_fail(static_cast<uint32_t>(40 + i), size, static_cast<uint64_t>(status));
        // Bind the owner-domain identity to the exact authenticated signed headers.
        // Each signed header authenticates its complete hash table; this pins the
        // full-envelope identity without trusting firmware-supplied hashes.
        if (count != 2 || i >= 2)
            return root_policy_fail(60, count);
        uint8_t headerDigest[32];
        if (!vr_xnu_crypto.sha256(bytes + offset, VR_HEADER_BYTES + VR_SIGNATURE_BYTES, headerDigest) ||
            memcmp(headerDigest, owner_policy_header_sha256[i], sizeof(headerDigest)))
            return root_policy_fail(static_cast<uint32_t>(61 + i), prefix32(headerDigest), prefix32(headerDigest + 4));
        verified_root_policies[i] = {bytes + offset, size};
        cursor += size;
    }
    if (cursor != length) return root_policy_fail(70, cursor, length);
    IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane);
    if (!chosen) return root_policy_fail(71);
    OSData *identity = OSDynamicCast(OSData, chosen->getProperty("boot-manifest-hash"));
    OSData *domain = OSDynamicCast(OSData, chosen->getProperty("owner-boot-manifest-domain"));
    if (!identity || identity->getLength() != sizeof(owner_boot_set_hash)) {
        chosen->release();
        return root_policy_fail(72, identity ? 1 : 0, identity ? identity->getLength() : 0);
    }
    const auto *identityBytes = static_cast<const uint8_t *>(identity->getBytesNoCopy());
    if (memcmp(identityBytes, owner_boot_set_hash, sizeof(owner_boot_set_hash))) {
        chosen->release();
        return root_policy_fail(73, prefix32(identityBytes), prefix32(identityBytes + 4));
    }
    if (!domain || domain->getLength() != sizeof(owner_boot_set_domain)) {
        chosen->release();
        return root_policy_fail(74, domain ? 1 : 0, domain ? domain->getLength() : 0);
    }
    const auto *domainBytes = static_cast<const uint8_t *>(domain->getBytesNoCopy());
    if (memcmp(domainBytes, owner_boot_set_domain, sizeof(owner_boot_set_domain))) {
        chosen->release();
        return root_policy_fail(75, prefix32(domainBytes), prefix32(domainBytes + 4));
    }
    chosen->release();
    verified_root_policy_count = count;
    return true;
}
