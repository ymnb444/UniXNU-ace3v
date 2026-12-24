#!/usr/bin/env python3
"""Compile the minimal iOS26 kernel boot support objects (UkeBootStages + sleep-ready stub).

The full display/GPU archive builder binds iPadOS 27 24A446 original-class ABI fixtures; the
iPhone 17,2 iOS 26 first-boot kernel only needs the boot-stage framebuffer checkpoint hooks and
the weak sleep interlock symbol. This script compiles those unchanged package sources with the
same arm64e compile recipe as the rest of the kernel and emits a force-loaded archive.
"""
import json, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/ios26-boot-stubs'
OUT.mkdir(parents=True, exist_ok=True)
recipe = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))

def compile_cpp(src, dst, extra=()):
    cmd, args, i = [], recipe['arguments'], 0
    while i < len(args):
        v = args[i]
        if v == recipe['file']:
            cmd.append(str(src))
        elif v == '-o':
            cmd += ['-o', str(dst)]; i += 1
        elif v in ('-MF', '-MT', '-MJ'):
            i += 1
        elif v == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not v.startswith('-W'):
            cmd.append(v)
        i += 1
    cmd += ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
            '-Wno-unnecessary-virtual-specifier', '-Wno-c99-designator',
            '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion',
            '-I', str(ROOT / '.cache/xnu-work/osfmk'), *extra]
    r = subprocess.run([str(x) for x in cmd], cwd=recipe['directory'], text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (OUT / (Path(dst).stem + '.compile.log')).write_text(r.stdout)
    if r.returncode:
        raise SystemExit(f'{src}: compile failed\n{r.stdout[-4000:]}')

stage = ROOT / 'kits/uke/UkeBootStages.cpp'
compile_cpp(stage, OUT / 'UkeBootStages.o', ('-I', str(ROOT / 'scripts')))
stub = OUT / 'ios26_sleep_stub.cpp'
stub.write_text('''
#include <stdint.h>
#include <stddef.h>
extern "C" bool uke_platform_sleep_ready(void) { return false; }
extern "C" void uke_sleep_probe(void) {}
extern "C" void boot_flight_cpu_status(uint64_t out[32]) { for (unsigned i = 0; i < 32; ++i) out[i] = 0; }
extern "C" int boot_flight_worker_stack(void *, uint64_t *, unsigned *, uint64_t *, uint64_t *) { return 0; }
extern "C" void *native_adreno_prepare_external(void *, uint32_t, const void *) { return nullptr; }
extern "C" void native_adreno_finish_external(void *) {}
extern "C" bool native_backlight_runtime_ready(void) { return false; }
extern "C" void native_adreno_log_publish_profiles(void) {}
extern "C" void native_legacy_method_trace(void *, uint32_t, const void *, uint32_t, unsigned) {}
extern "C" void sheng_cpufreq_poll(void) {}
extern "C" unsigned sheng_cpufreq_snapshot(uint32_t *state_mhz, uint32_t *vote_mhz) { (void)state_mhz; (void)vote_mhz; return 0; }
extern "C" void uke_trace_worker_status(void) {}
extern "C" void uke_gpu_export_start(void) {}
extern "C" void uke_pencil_log_capture(void) {}
extern "C" int sheng_boot_watchdog_policy(void *process, uint64_t scratch) { (void)process; (void)scratch; return 0; }

/* The full iPadOS 27 display/GPU/touch archive normally provides these. The iOS 26
   first-boot kernel intentionally omits that 24A446-ABI-bound archive until its
   original-class fixtures are regenerated for the iPhone 17,2 cache; these zero
   definitions satisfy UkeLastLog and the injected IOUserClient trace hooks. */
extern "C" {
volatile uint32_t native_touch_irq_stats[4];
volatile uint32_t native_touch_doze[4];
volatile uint32_t native_touch_cost[9];
uint32_t native_gpu_row_count;
char native_gpu_row_log[40][52];
char boot_log_autoreset_text[200];
char native_cpufreq_row[120];

volatile uint32_t native_battery_stats[16];
volatile uint32_t native_battery_dispatch[6];
volatile uint32_t native_cpufreq_ramp[9];
volatile uint32_t native_gpu_dcvs_reasons[9];
volatile uint32_t native_gpu_dcvs_windows[8];
volatile uint32_t native_gpu_pool_board[4];
volatile uint32_t native_gpu_power_stage;
volatile uint32_t native_gpu_dcvs[15];
volatile uint32_t native_gpu_dcvs_level_share[16];
uint32_t native_gpu_perf_vote[2];

volatile uint64_t native_adreno_fence_wake[8];
volatile uint64_t native_adreno_submit_us[8];
volatile uint64_t native_adreno_maint_walk[8];
volatile uint64_t native_adreno_map_met[7];
volatile uint64_t native_adreno_obs3_stats[2][26];
volatile uint64_t native_adreno_pool_scrubbing[16][2];
volatile uint64_t native_adreno_long_jobs[8][8];
volatile uint64_t native_adreno_slow_jobs[16][8];
volatile uint32_t native_adreno_bo_owners[24][4];
volatile uint32_t native_adreno_view_owners[24][4];
volatile uint32_t native_adreno_pool_state[12];
volatile uint32_t native_adreno_pool_views[5];
volatile uint32_t native_adreno_job_time[8];
volatile uint32_t native_adreno_stall_kick[26];
volatile uint32_t native_adreno_stall_hang;
volatile uint32_t native_adreno_stall_fault[32];
volatile uint32_t native_adreno_kernel_alloc_fail[6];
volatile uint32_t native_adreno_switch_timeout[2][30];
volatile uint32_t native_adreno_switch_timeouts;
volatile uint32_t native_adreno_mount_fail[4];
volatile uint32_t native_adreno_table_switches[8];
volatile uint32_t native_adreno_table_pages[4];
volatile uint32_t native_adreno_vm_fail[4];
volatile uint32_t native_adreno_recover_trace[4];
volatile uint32_t native_adreno_global_fault[4];
volatile uint32_t native_adreno_sync_audit[6];
volatile uint32_t native_adreno_sync_skips[2];
volatile uint32_t native_adreno_preempt_nudges;
volatile uint32_t native_adreno_preflight_ready;

volatile uint32_t native_legacy_swapstat[16];
volatile uint32_t native_legacy_scan_return[3];
volatile uint64_t native_legacy_e1_stats[16];
volatile uint64_t native_legacy_latch_stats[3];
}
''')

compile_cpp(stub, OUT / 'ios26_sleep_stub.o')
archive = OUT / 'libIos26BootStubs.a'
archive.unlink(missing_ok=True)
subprocess.run(['xcrun', 'ar', 'rcs', str(archive), str(OUT / 'UkeBootStages.o'), str(OUT / 'ios26_sleep_stub.o')], check=True)
print(f'ios26-boot-stubs: {archive}')
