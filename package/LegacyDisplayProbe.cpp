#pragma clang diagnostic ignored "-Wmacro-redefined"
// SPDX-License-Identifier: BSD-2-Clause-Patent
// Bounded offline original lifecycle instrument; no desktop claim.
// LegacyDisplayProbe.cpp of UniXNU-sheng; the late probe starts sheng's key store and HID probes and this board's
// VirtIO input, but no longer sheng's CPU frequency, GPU power and touch panel probes, which drive sheng hardware and
// are not part of this board's archive.
#include "UkeClassRegistration.h"
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOUserClient.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSSerialize.h>
#include <libkern/c++/OSData.h>
#include <kern/task.h>
#include <kern/thread.h>
#include <kern/queue.h>
#include <sys/proc.h>
#include <sys/vnode.h>
#include <sys/uio.h>
#include <sys/fcntl.h>
#include <pexpert/pexpert.h>
#include <mach/kmod.h>
#include <machine/machine_routines.h>
#pragma clang diagnostic ignored "-Wmacro-redefined"
extern "C" int vsnprintf(char *str, unsigned long size, const char *format, __builtin_va_list ap);
extern "C" kmod_info_t g_kernel_kmod_info;
#if __has_feature(ptrauth_calls)
extern "C" void native_legacy_display_sample27(const char *);
#endif
struct NativeExternalDisplayLink;
extern "C" IOReturn native_legacy_external_publish(IOService *) __attribute__((weak_import));
extern "C" IOReturn native_legacy_external_connect(const NativeExternalDisplayLink *) __attribute__((weak_import));
static bool primaryFrameRetired;

static void prepareExternalDisplay(IOPlatformExpert *platform, IORegistryEntry *tree) {
    unsigned enabled=0;
    if(!&native_legacy_external_publish || !platform || !tree ||
       !PE_parse_boot_argn("uke-dp-desktop",&enabled,sizeof(enabled)) || enabled!=1)return;
    auto *nub=new IOPlatformDevice;
    if(!nub || !nub->init()){OSSafeReleaseNULL(nub);return;}
    nub->setName("UkeDPDisplay");
    nub->setName("dp-display",gIODTPlane);
    constexpr char type[]="ext-display-subsystem";
    auto *property=OSData::withBytes(type,sizeof(type));
    const uint32_t externalIndex=1;
    auto *identity=OSData::withBytes(&externalIndex,sizeof(externalIndex));
    const bool configured=property && identity && nub->setProperty("device_type",property) &&
                          nub->setProperty("external",identity);
    OSSafeReleaseNULL(property);
    OSSafeReleaseNULL(identity);
    bool attached=configured && nub->attach(platform);
    bool started=attached && nub->start(platform);
    bool inTree=started && nub->attachToParent(tree,gIODTPlane);
    const auto result=inTree?native_legacy_external_publish(nub):kIOReturnNoResources;
    if(result==kIOReturnSuccess) {
        nub->release(); // The external framebuffer and both registry planes own the provider.
        return;
    }
    printf("[dp desktop] provider failed attach=%u start=%u dt=%u status=%x\n",attached,started,inTree,result);
    if(inTree)nub->detachFromParent(tree,gIODTPlane);
    if(started)nub->stop(platform);
    if(attached)nub->detach(platform);
    nub->release();
}

IOReturn uke_dp_set_external_display(const NativeExternalDisplayLink *link) {
    if(!&native_legacy_external_connect)return kIOReturnUnsupported;
    if(link && !__atomic_load_n(&primaryFrameRetired,__ATOMIC_ACQUIRE))return kIOReturnNotFound;
    return native_legacy_external_connect(link);
}
/* The panic screen copies its message here (scripts/xnu-panic-screen.c, address resolved by the patcher): the screen parks the
 * panic's CPU but the probe's heartbeat thread keeps running on another one, so the message reaches the log there even when the
 * panel cannot be read and the pram hand-off does not land. */
extern "C" {volatile char uke_panic_shadow[1024];volatile uint32_t uke_panic_shadow_len;}
extern "C" void native_legacy_display_static_init(void) __asm__("__GLOBAL__sub_I_NativeLegacyDisplay.cpp");
extern "C" IOService *native_legacy_display_allocate(void);
extern "C" void native_gop_presenter_static_init(void) __asm__("__GLOBAL__sub_I_NativeGOPPresenter.cpp");
extern "C" IOService *native_gop_presenter_create(void);
static IOService *pendingLegacyDisplay;
static IOService *activeGOPPresenter,*activeGOPNub;
// GPU hand-off presenter (sheng-fb-gpu=1, phase 4): lives beside the display driver, which offers it frames instead of copying them.
static IOService *gpuHandoffPresenter;
extern "C" bool native_gop_gpu_offer(IOService *,void *display,IOMemoryDescriptor *,uint64_t stride,uint32_t width,uint32_t height,uint32_t format);
extern "C" void native_gop_presenter_set_source(IOService *presenter,IOService *nub);
volatile uint32_t native_legacy_gpu_fallbacks,native_legacy_gpu_last_status;
static IOService *activeLegacyDisplay;
// Keep one diagnostic mapping alive until reboot, even after backend stop.
// The pulse is permanently closed before any system-frame copy.
static IOMemoryMap *diagnosticAnchorMapping;
extern "C" int boot_progress_pulse_anchor(uintptr_t,uint64_t,unsigned,unsigned,unsigned) __attribute__((weak_import));
static IORegistryEntry *unitScaleChosen;
static bool unitScaleAdded,unitRotationAdded;
static void finishUnitScalePolicy(bool keep) {
    if(unitScaleChosen && !keep) {
        if(unitScaleAdded)unitScaleChosen->removeProperty("display-scale");
        if(unitRotationAdded)unitScaleChosen->removeProperty("display-rotation");
    }
    OSSafeReleaseNULL(unitScaleChosen);unitScaleAdded=false;unitRotationAdded=false;
}
static bool publishOrMatchWord(IORegistryEntry *entry,const char *key,uint32_t value,bool &added) {
    OSObject *previous=entry->getProperty(key);
    if(previous) {
        OSData *data=OSDynamicCast(OSData,previous);uint32_t word=0;
        if(!data || data->getLength()!=sizeof(word))return false;
        memcpy(&word,data->getBytesNoCopy(),sizeof(word));return word==value;
    }
    OSData *data=OSData::withBytes(&value,sizeof(value));
    bool result=data && entry->setProperty(key,data);OSSafeReleaseNULL(data);added=result;return result;
}
extern "C" {
volatile uint32_t native_legacy_stage;
volatile int native_legacy_meta_status=-1;
volatile uint32_t native_legacy_init_result,native_legacy_start_result,native_legacy_probe_match;
volatile uint32_t native_legacy_parent_match,native_legacy_object_size,native_legacy_released;
volatile uint64_t native_legacy_object,native_legacy_nub,native_legacy_workloop;
volatile uint32_t native_legacy_guard_slot;
volatile uint64_t native_legacy_guard_object,native_legacy_guard_caller;
volatile int native_legacy_surface_status=-1;
volatile uint32_t native_legacy_surface_found;
volatile uint64_t native_legacy_video_base,native_legacy_video_bytes;
volatile uint64_t native_legacy_gop_map,native_legacy_gop_virtual,native_legacy_gop_physical,native_legacy_gop_bytes;
volatile uint32_t native_legacy_gop_width,native_legacy_gop_height;
volatile uint32_t native_legacy_registration_calls,native_legacy_properties_length;
volatile uint32_t native_legacy_dt_attached;
volatile int native_legacy_unit_scale_status=-1;
volatile uint32_t native_legacy_unit_scale_calls,native_legacy_chosen_scale,native_legacy_chosen_rotation;
volatile uint32_t native_legacy_pm_stage,native_legacy_pm_calls,native_legacy_pm_callbacks,native_legacy_pm_ordinal;
volatile int native_legacy_pm_status=-1;
volatile uint32_t native_legacy_swap_validation_calls,native_legacy_swap_validation_result,native_legacy_swap_validation_reason;
volatile uint64_t native_legacy_swap_request,native_legacy_swap_surface;
volatile uint32_t native_legacy_transfer_calls;
volatile int native_legacy_transfer_status=-1;
volatile uint64_t native_legacy_transfer_bytes,native_legacy_transfer_request;
volatile uint32_t native_legacy_retirement_calls,native_legacy_retired_generation,native_legacy_presented_generation,native_legacy_retired_frames;
volatile uint64_t native_legacy_retired_current,native_legacy_retired_pending;
char native_legacy_properties[4096];
volatile uint32_t native_legacy_client_calls,native_legacy_client_type;
volatile int native_legacy_client_pid,native_legacy_client_status=-1;
volatile uint64_t native_legacy_client_task,native_legacy_client_object;
char native_legacy_client_class[64];
extern kern_return_t OSKextLoadKextWithIdentifier(const char *);
extern int boot_progress_prepare_scanout(void) __attribute__((weak_import));
extern void boot_progress_cancel_scanout(void) __attribute__((weak_import));
extern void boot_progress_stage(const char *) __attribute__((weak_import));
volatile uint32_t native_legacy_prepare_calls,native_legacy_prepare_reason,native_legacy_prepare_attempts;
volatile uint32_t native_legacy_prepare_failures,native_legacy_prepare_retried,native_legacy_prepare_max_attempts;
volatile uint64_t native_legacy_prepare_wait_us;
static uint64_t probeNowUs(void) {uint64_t ns;absolutetime_to_nanoseconds(mach_absolute_time(),&ns);return ns/1000;}
bool native_legacy_prepare_scanout(void) {
    native_legacy_prepare_calls=native_legacy_prepare_calls+1;native_legacy_prepare_reason=0;native_legacy_prepare_attempts=0;
    if (!boot_progress_prepare_scanout) return true;
    if (ml_at_interrupt_context()) {native_legacy_prepare_reason=1;return false;}
    if (!ml_get_interrupts_enabled()) {native_legacy_prepare_reason=2;return false;}
    // Yield to any in-flight diagnostic writer; never spin on a preempted
    // holder or claim a frame that the console can still overwrite.
    const uint64_t began=probeNowUs();
    for (unsigned attempt=0;attempt<100;++attempt) {
        native_legacy_prepare_attempts=attempt+1;
        if (boot_progress_prepare_scanout()) {
            if(attempt) {
                native_legacy_prepare_retried=native_legacy_prepare_retried+1;native_legacy_prepare_wait_us=native_legacy_prepare_wait_us+(probeNowUs()-began);
                if(attempt+1>native_legacy_prepare_max_attempts)native_legacy_prepare_max_attempts=attempt+1;
            }
            return true;
        }
        IOSleep(1);
    }
    native_legacy_prepare_failures=native_legacy_prepare_failures+1;native_legacy_prepare_wait_us=native_legacy_prepare_wait_us+(probeNowUs()-began);
    native_legacy_prepare_reason=3;
    if(boot_progress_cancel_scanout)boot_progress_cancel_scanout();
    return false;
}
__attribute__((noinline)) void native_legacy_display_checkpoint(void) {__asm__ volatile("" ::: "memory");}
__attribute__((noinline)) void native_legacy_gop_mapping_checkpoint(void) {__asm__ volatile("" ::: "memory");}
__attribute__((noinline)) void native_legacy_client_checkpoint(void) {__asm__ volatile("" ::: "memory");}
void native_legacy_pm_observed(unsigned stage,IOReturn status,unsigned long ordinal) {
    native_legacy_pm_stage=stage;native_legacy_pm_status=status;native_legacy_pm_ordinal=(uint32_t)ordinal;
    native_legacy_pm_calls=native_legacy_pm_calls+1;
    if(stage==3)native_legacy_pm_callbacks=native_legacy_pm_callbacks+1;
}
__attribute__((noinline)) void native_legacy_swap_validation_checkpoint(bool,unsigned,const void *,const void *) {__asm__ volatile("" ::: "memory");}
// Last rejected swap request, copied from the original request layout the validator reads (offsets
// qualified in NativeLegacyDisplay::validateSwap). Observation only; nothing here changes the verdict.
volatile uint32_t native_legacy_swap_accepted_count,native_legacy_swap_rejected_count,native_legacy_rej_reason;
volatile uint64_t native_legacy_rej_surfaces[4];
volatile uint32_t native_legacy_rej_state[3],native_legacy_rej_options[3],native_legacy_rej_size[2],native_legacy_rej_rects[2][4];
char native_legacy_rej_class[32];
volatile uint64_t native_legacy_rej_surface[7];   // width, height, format, planes, stride, allocation, descriptor bytes of the last rejected surface
static unsigned rejSurfaceLogged;
void native_legacy_surface_rejected(uint64_t width,uint64_t height,uint32_t format,uint32_t planes,uint64_t stride,uint64_t allocation,uint64_t bytes) {
    native_legacy_rej_surface[0]=width;native_legacy_rej_surface[1]=height;native_legacy_rej_surface[2]=format;native_legacy_rej_surface[3]=planes;
    native_legacy_rej_surface[4]=stride;native_legacy_rej_surface[5]=allocation;native_legacy_rej_surface[6]=bytes;
    // The reason-4 verdict names no failing check, so print the surface it read: `stride >= width*4`, `allocation >=
    // stride*height` and `bytes >= allocation` are the bounds test, and `nativeScanoutFormat` takes 'BGRA' (0 planes) or
    // 'RGhA' half float (0 planes). Six lines are enough to tell a wrong format from a short allocation.
    if(rejSurfaceLogged<6) {
        ++rejSurfaceLogged;
        printf("UKE: swap surface refused w=%llu h=%llu fmt=%x planes=%u stride=%llu alloc=%llu bytes=%llu\n",
            (unsigned long long)width,(unsigned long long)height,(unsigned)format,(unsigned)planes,
            (unsigned long long)stride,(unsigned long long)allocation,(unsigned long long)bytes);
    }
}
static void recordRejectedSwap(unsigned reason,const void *request,const void *surface) {
    const unsigned char *bytes=reinterpret_cast<const unsigned char *>(request);
    if(!bytes)return;
    native_legacy_rej_reason=reason;
    uint64_t surfaces[4]={};memcpy(surfaces,bytes+2624,sizeof(surfaces));
    for(unsigned i=0;i<4;++i)native_legacy_rej_surfaces[i]=surfaces[i];
    const unsigned stateOffsets[3]={792,796,800},optionOffsets[3]={804,808,812};
    for(unsigned i=0;i<3;++i){uint32_t a=0,b=0;memcpy(&a,bytes+stateOffsets[i],4);memcpy(&b,bytes+optionOffsets[i],4);
        native_legacy_rej_state[i]=a;native_legacy_rej_options[i]=b;}
    uint32_t w=0,h=0;memcpy(&w,bytes+816,4);memcpy(&h,bytes+820,4);native_legacy_rej_size[0]=w;native_legacy_rej_size[1]=h;
    const unsigned rectOffsets[2]={17,81};
    for(unsigned r=0;r<2;++r){uint32_t rect[4]={};memcpy(rect,bytes+rectOffsets[r],sizeof(rect));
        for(unsigned i=0;i<4;++i)native_legacy_rej_rects[r][i]=rect[i];}
    char name[32]={};
    if(surface){const OSObject *object=reinterpret_cast<const OSObject *>(surface);
        const OSMetaClass *meta=object->getMetaClass();const char *cls=meta?meta->getClassName():nullptr;
        if(cls)strlcpy(name,cls,sizeof(name));}
    memcpy(native_legacy_rej_class,name,sizeof(name));
}
// Content statistics of presented frames (copy = kind 0, blank fill = kind 1): the first 32 are kept, with the time
// in seconds since the first frame. A per-frame record shows the animation cadence and when the OS blanks the panel.
#define NATIVE_LEGACY_FRAMES 32
volatile uint32_t native_legacy_frame_count;
volatile uint32_t native_legacy_frame_kind[NATIVE_LEGACY_FRAMES];
volatile uint32_t native_legacy_frame_time[NATIVE_LEGACY_FRAMES];
volatile uint64_t native_legacy_frame_stats[NATIVE_LEGACY_FRAMES][5];
static uint64_t frameEpoch;
void native_legacy_frame_observed(unsigned kind,uint64_t count,uint64_t minx,uint64_t miny,uint64_t maxx,uint64_t maxy) {
    uint32_t n=native_legacy_frame_count;
    uint64_t now,frequency;
    __asm__ volatile("isb\n\tmrs %0, cntpct_el0":"=r"(now));__asm__ volatile("mrs %0, cntfrq_el0":"=r"(frequency));
    if(!frameEpoch)frameEpoch=now;
    if(n<NATIVE_LEGACY_FRAMES) {
        native_legacy_frame_kind[n]=kind;
        native_legacy_frame_time[n]=frequency?(uint32_t)((now-frameEpoch)/frequency):0;
        native_legacy_frame_stats[n][0]=count;native_legacy_frame_stats[n][1]=minx;native_legacy_frame_stats[n][2]=miny;
        native_legacy_frame_stats[n][3]=maxx;native_legacy_frame_stats[n][4]=maxy;
    }
    native_legacy_frame_count=n+1;
}
volatile uint32_t native_legacy_frame_colors[8][4];
volatile uint64_t native_legacy_frame_color_counts[8][4],native_legacy_frame_color_other[8];
// Called right after the matching native_legacy_frame_observed(); fills slot count-1 (or the blank slot).
void native_legacy_frame_colors_observed(const uint32_t *colors,const uint64_t *counts,uint64_t other) {
    uint32_t n=native_legacy_frame_count;
    if(!n || n>8)return;   // dominant colours are kept for the first eight frames only
    n-=1;
    for(unsigned i=0;i<4;++i){native_legacy_frame_colors[n][i]=colors[i];native_legacy_frame_color_counts[n][i]=counts[i];}
    native_legacy_frame_color_other[n]=other;
}
// The life of every accepted swap, from the kernel's side: validated (the client submitted it), offered to the GPU copy (or started on the CPU),
// and retired. Times are microseconds since boot; the last 64 are kept.
struct SwapEvent {uint64_t submitted,offered,done;uint32_t number;};
static SwapEvent swapEvents[64];static uint32_t swapEventCount;
extern "C" void native_legacy_swap_stage(unsigned stage) {
    if(stage==3) {
        static unsigned kicks;
        if(++kicks<=4)printf("UKE: kick %u\n",kicks);
        return;
    }
    const uint64_t now=probeNowUs();
    uint32_t total=swapEventCount;
    if(stage==0) {
        SwapEvent &e=swapEvents[total%64];e={now,0,0,total+1};swapEventCount=total+1;return;
    }
    uint32_t first=total>64?total-64:0;
    for(uint32_t i=first;i<total;++i) {
        SwapEvent &e=swapEvents[i%64];
        if(stage==1 && !e.offered && !e.done){e.offered=now;return;}
        if(stage==2 && !e.done){e.done=now;if(!e.offered)e.offered=now;return;}
    }
}
extern "C" unsigned native_legacy_swap_timeline(char *out,unsigned cap) {
    unsigned at=0;out[0]=0;
    uint32_t total=swapEventCount,first=total>40?total-40:0;
    for(uint32_t i=first;i<total && at+90<cap;++i) {
        const SwapEvent &e=swapEvents[i%64];
        uint64_t previous=i>first?swapEvents[(i-1)%64].submitted:e.submitted;
        at+=snprintf(out+at,cap-at,"W%u t=%llu.%03llus +%llums offer=%lldms done=%lldms\n",e.number,(unsigned long long)(e.submitted/1000000),
            (unsigned long long)((e.submitted/1000)%1000),(unsigned long long)((e.submitted-previous)/1000),
            e.offered?(long long)((e.offered-e.submitted)/1000):-1LL,e.done?(long long)((e.done-e.submitted)/1000):-1LL);
    }
    return at;
}
extern "C" unsigned native_legacy_prepare_report(char *out,unsigned cap) {
    return snprintf(out,cap,"prepare calls=%u failures=%u retried=%u max_attempts=%u waited_ms=%llu",native_legacy_prepare_calls,native_legacy_prepare_failures,
        native_legacy_prepare_retried,native_legacy_prepare_max_attempts,(unsigned long long)(native_legacy_prepare_wait_us/1000));
}
void native_legacy_swap_validation_observed(bool accepted,unsigned reason,const void *request,const void *surface) {
    if(native_legacy_swap_validation_calls<8)
        printf("UKE: swap %u accepted=%u reason=%u surface=%p\n",
            native_legacy_swap_validation_calls+1,(unsigned)accepted,reason,surface);
    if(accepted)native_legacy_swap_stage(0);
    if(accepted)native_legacy_swap_accepted_count=native_legacy_swap_accepted_count+1;
    else {native_legacy_swap_rejected_count=native_legacy_swap_rejected_count+1;recordRejectedSwap(reason,request,surface);}
    native_legacy_swap_validation_calls=native_legacy_swap_validation_calls+1;
    native_legacy_swap_validation_result=accepted;native_legacy_swap_validation_reason=reason;
    native_legacy_swap_request=(uintptr_t)request;native_legacy_swap_surface=(uintptr_t)surface;
    native_legacy_swap_validation_checkpoint(accepted,reason,request,surface);
}
// Time of the pixel copy into the scanout buffer (counter ticks): swaps completed, last/maximum/sum, for the banner.
volatile uint64_t native_legacy_copy_n,native_legacy_copy_last,native_legacy_copy_max,native_legacy_copy_sum,native_legacy_copy_bytes_last,native_legacy_copy_bytes_sum;
void native_legacy_copy_timing_observed(uint64_t ticks,uint64_t bytes) {
    native_legacy_copy_bytes_last=bytes;native_legacy_copy_bytes_sum=native_legacy_copy_bytes_sum+bytes;
    native_legacy_copy_n=native_legacy_copy_n+1;native_legacy_copy_last=ticks;native_legacy_copy_sum=native_legacy_copy_sum+ticks;
    if(ticks>native_legacy_copy_max)native_legacy_copy_max=ticks;
}
// The display refresh tick (NativeLegacyDisplay, sheng-vsync): vsync messages sent, arms, idle stops, late ticks, starts and refresh
// properties reported at that rate, and the rate. The banner shows the totals with the other display counters.
static volatile uint64_t vsyncEvents[6];
static volatile unsigned vsyncHz;
void native_legacy_vsync_observed(unsigned event,unsigned hz) {
    if(event<6)vsyncEvents[event]=vsyncEvents[event]+1;
    vsyncHz=hz;
}
extern "C" unsigned native_legacy_vsync_report(char *out,unsigned cap) {
    return snprintf(out,cap,"vsync hz=%u sent=%llu arms=%llu idle=%llu late=%llu start=%llu refresh=%llu",vsyncHz,
        (unsigned long long)vsyncEvents[1],(unsigned long long)vsyncEvents[0],(unsigned long long)vsyncEvents[2],
        (unsigned long long)vsyncEvents[3],(unsigned long long)vsyncEvents[4],(unsigned long long)vsyncEvents[5]);
}
// XNU's console switch keeps drawing text into the firmware frame buffer that
// the display stack now presents over. Once launchd starts a daemon storm the
// 3200x2136 scroll work can wedge the console and stop every later log line;
// muting the screen console after the first frame keeps the msgbuf (and the
// pram ring) alive. Panic text still reaches the pram dump.
extern "C" int disableConsoleOutput;
static int native_legacy_console_muted;
static void native_legacy_mute_console(void) {
    unsigned enabled=0;
    PE_parse_boot_argn("offline-legacy-noconsole",&enabled,sizeof(enabled));
    if(enabled!=1 || native_legacy_console_muted)return;
    native_legacy_console_muted=1;
    printf("UKE: screen console muted after the first frame\n");
    disableConsoleOutput=1;
}
__attribute__((noinline)) void native_legacy_transfer_observed(IOReturn status,const void *request,uint64_t bytes) {
    native_legacy_transfer_calls=native_legacy_transfer_calls+1;
    if(native_legacy_transfer_calls<=4)
        printf("UKE: transfer %u status=%x bytes=%llu\n",
            native_legacy_transfer_calls,(unsigned)status,(unsigned long long)bytes);
    if(status==kIOReturnSuccess){native_legacy_swap_stage(2);native_legacy_mute_console();}
    native_legacy_transfer_status=status;native_legacy_transfer_request=(uintptr_t)request;native_legacy_transfer_bytes=bytes;
    if(status!=kIOReturnSuccess && boot_progress_stage) {
        char message[120];snprintf(message,sizeof(message),"DISPLAY COPY FAILED status=%08x prepare=%u tries=%u",
          (unsigned)status,native_legacy_prepare_reason,native_legacy_prepare_attempts);
        boot_progress_stage(message);
    }
}
// The frame's format has to reach the presenter: the display offers NGP_DIRECT for a frame the pipes scan themselves (the client only
// answers when that frame's GPU work retired) and NGP_BGRX8888 / NGP_RGBA16F_* for one it should copy. This forwarder used to drop the
// argument, so the client read a register's leftovers (0x0a, 0x72 on device), refused every offer and the display fell back to scanning
// frames the GPU was still writing - the wallpaper that "grew from the top down".
bool native_legacy_gpu_offer(void *display,IOMemoryDescriptor *memory,uint64_t stride,uint32_t width,uint32_t height,uint32_t format) {
    return gpuHandoffPresenter && native_gop_gpu_offer(gpuHandoffPresenter,display,memory,stride,width,height,format);
}
void native_legacy_gpu_fallback_observed(int status) {
    native_legacy_gpu_last_status=(uint32_t)status;native_legacy_gpu_fallbacks=native_legacy_gpu_fallbacks+1;
}
__attribute__((noinline)) void native_legacy_retirement_observed(IOService *display) {
    const unsigned char *bytes=reinterpret_cast<const unsigned char *>(display);
    uint64_t current=0,pending=0;
    memcpy(&current,bytes+0x1790,8);memcpy(&pending,bytes+0x1798,8);
    native_legacy_retired_current=current;native_legacy_retired_pending=pending;
    native_legacy_retirement_calls=native_legacy_retirement_calls+1;
    if(native_legacy_retirement_calls==1 && reinterpret_cast<uintptr_t>(display)==native_legacy_object)
        __atomic_store_n(&primaryFrameRetired,true,__ATOMIC_RELEASE);
    if(native_legacy_retirement_calls<=8)
        printf("UKE: retire %u cur=%llx head=%llx\n",
            native_legacy_retirement_calls,(unsigned long long)current,(unsigned long long)pending);
}
// The display object's properties as they are now (the registration copy above predates setDisplayRefreshProperties and the rest): for the
// UFS log. Returns the bytes written (NUL-terminated).
extern "C" unsigned native_legacy_properties_now(char *out,unsigned cap) {
    if(!out || !cap)return 0;
    out[0]=0;
    IOService *display=reinterpret_cast<IOService *>(native_legacy_object);
    if(!display)return 0;
    OSSerialize *xml=OSSerialize::withCapacity(8192);
    unsigned size=0;
    if(xml && display->serializeProperties(xml)) {
        size=xml->getLength();if(size>=cap)size=cap-1;
        memcpy(out,xml->text(),size);out[size]=0;
    }
    OSSafeReleaseNULL(xml);
    return size;
}
void native_legacy_registration_observed(IOService *display) {
    native_legacy_registration_calls=native_legacy_registration_calls+1;
    OSSerialize *xml=OSSerialize::withCapacity(2048);
    if(xml && display->serializeProperties(xml)) {
        unsigned size=xml->getLength();if(size>=sizeof(native_legacy_properties))size=sizeof(native_legacy_properties)-1;
        memcpy(native_legacy_properties,xml->text(),size);native_legacy_properties[size]=0;native_legacy_properties_length=size;
    }
    OSSafeReleaseNULL(xml);
}
void native_legacy_client_enter(task_t task,uint32_t type) {
    native_legacy_client_calls=native_legacy_client_calls+1;native_legacy_client_task=(uintptr_t)task;
    native_legacy_client_type=type;native_legacy_client_pid=task?proc_pid((proc_t)get_bsdtask_info(task)):0;
}
// Every framebuffer user client seen (object, pid), with what it does: the original client's vtable is copied and two entries (externalMethod, slot 168,
// and registerNotificationPort(port,type,refCon), slot 175) are pointed at wrappers that count and forward to the original function. The original code
// is not touched; only this object's vptr names the copy. XNU's ARM64 vptr points at slot 0 (the original code dispatches with ldr x8,[vptr,#slot*8]).
enum {kSeenClients=128,kSelectors=96,kRegEvents=8,kVtableSlots=256};
struct ClientStat {
    uintptr_t object;int pid;uint32_t calls,fails;uint32_t selector_calls[kSelectors],selector_fails[kSelectors],selector_status[kSelectors];
    unsigned regs;struct {uint32_t type;uint64_t port;uint32_t ref,status;} reg[kRegEvents];
    uint64_t sel6_first[3],sel6_last[3];uint32_t sel6_distinct;uint64_t sel6_seen[8][3];uint32_t sel6_calls[8],sel6_fails[8],sel6_status[8];
    uint32_t seq_count;struct {uint32_t a,b,c,status,done,presented;} seq[24];
    uintptr_t original_external,original_register;
};
static ClientStat seenClients[kSeenClients];static unsigned seenClientCount;
// The legacy slot-168/175 observer is for the unsigned arm64 ABI only.
// arm64e signs both the object vptr and address-diversified vtable entries;
// raw table copying and old selector adaptations cannot be used there.
#if !__has_feature(ptrauth_calls)
typedef IOReturn (*ExternalFn)(IOUserClient *,uint32_t,IOExternalMethodArguments *,IOExternalMethodDispatch *,OSObject *,void *);
typedef IOReturn (*RegisterFn)(IOUserClient *,mach_port_t,UInt32,UInt32);
static ClientStat *statFor(IOUserClient *client) {
    for(unsigned i=0;i<seenClientCount;++i)if(seenClients[i].object==(uintptr_t)client)return &seenClients[i];
    return nullptr;
}
static void dumpSwapInput(const IOExternalMethodArguments *args) {
    // What userland actually passes to SwapEnd: size, delivery form and the
    // first 0x120 bytes. The record layout names the surfaces and the mask the
    // own-present path would need.
    if(!args)return;
    printf("UKE: swap-in size=%u in=%u desc=%u scalar=%u/%u structOut=%u\n",
        (unsigned)args->structureInputSize,args->structureInput?1u:0u,
        args->structureInputDescriptor?1u:0u,
        (unsigned)args->scalarInputCount,(unsigned)args->scalarOutputCount,
        (unsigned)args->structureOutputSize);
    const unsigned char *p=reinterpret_cast<const unsigned char *>(args->structureInput);
    unsigned n=args->structureInputSize;
    if(!p||!n)return;
    // 0x360 covers every field the original swap_submit reads (the last is the
    // per-layer flag block ending at +0x351); 0x120 only reached the header.
    if(n>0x360)n=0x360;
    for(unsigned off=0;off<n;off+=32) {
        char line[160];unsigned at=snprintf(line,sizeof(line),"UKE: swap+%03x",off);
        for(unsigned k=0;k<32&&off+k+4<=n;k+=4) {
            if(at+12>=sizeof(line))break;
            uint32_t v;memcpy(&v,p+off+k,4);
            at+=snprintf(line+at,sizeof(line)-at," %08x",v);
        }
        printf("%s\n",line);
    }
}
static void dumpSwapQueue(const char *tag,unsigned nth,IOReturn status) {
    // The original current/pending pointers, the active-list head the SwapEnd
    // gate action walks (+5496) and the family state words, including the
    // +5840 powered word.
    const unsigned char *object=reinterpret_cast<const unsigned char *>(native_legacy_object);
    uint64_t current=0,head=0,active=0;uint32_t state[10]={};
    if(object) {
        memcpy(&current,object+5472,8);memcpy(&head,object+5480,8);memcpy(&active,object+5496,8);
        for(unsigned k=0;k<10;++k)memcpy(&state[k],object+5808+4*k,4);
    }
    printf("UKE: %s %u status=%x current=%llx head=%llx active=%llx state=%x/%x/%x/%x/%x/%x/%x/%x/%x/%x\n",
        tag,nth,(unsigned)status,(unsigned long long)current,(unsigned long long)head,
        (unsigned long long)active,
        state[0],state[1],state[2],state[3],state[4],state[5],state[6],state[7],state[8],state[9]);
}
static IOReturn wrappedExternal(IOUserClient *client,uint32_t selector,IOExternalMethodArguments *args,IOExternalMethodDispatch *dispatch,OSObject *target,void *ref) {
    ClientStat *stat=statFor(client);
    unsigned calls=(stat && selector<kSelectors)?stat->selector_calls[selector]:0;
    bool traced=stat && selector<kSelectors && calls<2;
    if(traced)printf("UKEMEM: sel %u enter calls=%u\n",(unsigned)selector,calls+1);
    if(stat && selector==5 && stat->selector_calls[5]<2) {
        // The original SwapEnd gate action consumes the request from the
        // +5496 list before returning, so dump and drive the queue first.
        dumpSwapQueue("swap-before",stat->selector_calls[5]+1,kIOReturnSuccess);
        void *display=reinterpret_cast<void *>((uintptr_t)native_legacy_object);
        if(display) {
            void **vptr=*reinterpret_cast<void ***>(display);
            typedef void (*Kick)(void *);
            if(vptr && vptr[290]) {
                printf("UKE: self-kick\n");
                reinterpret_cast<Kick>(vptr[290])(display);
            }
        }
        dumpSwapInput(args);
    }
    // The original swap_end rejects any structureInputSize but 1288 (0x508)
    // before swap_submit can run, and this userland builds a 1200-byte record:
    // every swap then died as `accepted=0 reason=2 surface=0` because the
    // request's surface slots (+2624) were never translated from the record's
    // per-layer IDs (+0x9c). Every record field swap_submit reads lives below
    // 1200, so pad a kernel copy up to the expected size and let the original
    // path translate and present it; offline-legacy-swap-pad=0 disables.
    void *swapPad=nullptr;const void *swapSavedInput=nullptr;uint32_t swapSavedSize=0;
    unsigned swapPadEnabled=1;PE_parse_boot_argn("offline-legacy-swap-pad",&swapPadEnabled,sizeof(swapPadEnabled));
    if(stat && selector==5 && swapPadEnabled!=0 && args && args->structureInput &&
       args->structureInputSize>=0x9c && args->structureInputSize<0x508) {
        swapPad=IOMalloc(0x508);
        if(swapPad) {
            memset(swapPad,0,0x508);
            memcpy(swapPad,args->structureInput,args->structureInputSize);
            swapSavedInput=args->structureInput;swapSavedSize=args->structureInputSize;
            args->structureInput=swapPad;args->structureInputSize=0x508;
            static unsigned swapPadLogged;
            if(swapPadLogged<4){++swapPadLogged;
                printf("UKE: swap-in size=%u padded to 1288\n",(unsigned)swapSavedSize);}
        }
    }
    IOReturn status=stat?reinterpret_cast<ExternalFn>(stat->original_external)(client,selector,args,dispatch,target,ref):kIOReturnNotAttached;
    if(swapPad) {args->structureInput=swapSavedInput;args->structureInputSize=swapSavedSize;IOFree(swapPad,0x508);}
    if(traced)printf("UKEMEM: sel %u exit %x\n",(unsigned)selector,(unsigned)status);
    if(stat && selector==5 && stat->selector_calls[5]<3) dumpSwapQueue("swap-end",stat->selector_calls[5]+1,status);
    if(stat && selector==6 && stat->selector_calls[6]<3) dumpSwapQueue("swap-wait",stat->selector_calls[6]+1,status);
    if(stat) {
        if(selector==6 && args && args->scalarInput && args->scalarInputCount>=3) {
            const uint64_t *in=args->scalarInput;
            if(!stat->sel6_distinct && !stat->sel6_first[0] && !stat->sel6_first[1])memcpy(stat->sel6_first,in,sizeof stat->sel6_first);
            memcpy(stat->sel6_last,in,sizeof stat->sel6_last);
            int at=-1;
            for(unsigned k=0;k<stat->sel6_distinct && k<8;++k)if(!memcmp(stat->sel6_seen[k],in,24))at=(int)k;
            if(at<0 && stat->sel6_distinct<8){at=(int)stat->sel6_distinct++;memcpy(stat->sel6_seen[at],in,24);}
            if(stat->seq_count<24){
                auto &e=stat->seq[stat->seq_count++];e.a=(uint32_t)in[0];e.b=(uint32_t)in[1];e.c=(uint32_t)in[2];e.status=(uint32_t)status;
                const unsigned char *object=reinterpret_cast<const unsigned char *>(native_legacy_object);
                e.done=e.presented=0;if(object){memcpy(&e.done,object+5820,4);memcpy(&e.presented,object+5824,4);}
            }
            if(at>=0){++stat->sel6_calls[at];if(status)++stat->sel6_fails[at];stat->sel6_status[at]=(uint32_t)status;}
        }
        ++stat->calls;if(status)++stat->fails;
        if(selector<kSelectors){++stat->selector_calls[selector];if(status)++stat->selector_fails[selector];stat->selector_status[selector]=(uint32_t)status;}
    }
    return status;
}
static IOReturn wrappedRegister(IOUserClient *client,mach_port_t port,UInt32 type,UInt32 refCon) {
    ClientStat *stat=statFor(client);
    IOReturn status=stat?reinterpret_cast<RegisterFn>(stat->original_register)(client,port,type,refCon):kIOReturnNotAttached;
    if(stat && stat->regs<kRegEvents){auto &e=stat->reg[stat->regs++];e.type=type;e.port=(uint64_t)(uintptr_t)port;e.ref=refCon;e.status=(uint32_t)status;}
    return status;
}
static void interpose(IOUserClient *client,int pid) {
    if(seenClientCount>=kSeenClients) {
        static int logged;
        if(!logged){logged=1;printf("UKEMEM: client table full (%u); power selectors are no longer suppressed\n",(unsigned)seenClientCount);}
        return;
    }
    ClientStat &stat=seenClients[seenClientCount];
    memset(&stat,0,sizeof stat);
    uintptr_t *vtable=*reinterpret_cast<uintptr_t **>(client);
    uintptr_t *copy=static_cast<uintptr_t *>(IOMalloc(kVtableSlots*sizeof(uintptr_t)));
    if(!copy)return;
    memcpy(copy,vtable,kVtableSlots*sizeof(uintptr_t));
    stat.object=(uintptr_t)client;stat.pid=pid;stat.original_external=copy[168];stat.original_register=copy[175];
    copy[168]=(uintptr_t)&wrappedExternal;copy[175]=(uintptr_t)&wrappedRegister;
    ++seenClientCount;
    *reinterpret_cast<uintptr_t **>(client)=copy;
}
#endif // legacy unsigned-vtable interposition
// The display object's state words the original wait selector tests (offsets 5832..5864, as dwords), for the log.
extern "C" unsigned native_legacy_state_words(char *out,unsigned cap) {
    out[0]=0;
    const unsigned char *object=reinterpret_cast<const unsigned char *>(native_legacy_object);
    if(!object)return 0;
    unsigned at=snprintf(out,cap,"d+5808:");
    for(unsigned o=5808;o<5872 && at+16<cap;o+=4){uint32_t v;memcpy(&v,object+o,4);at+=snprintf(out+at,cap-at," %x",v);}
    return at;
}
extern "C" unsigned native_legacy_clients_dump(char *out,unsigned cap) {
    unsigned at=0;out[0]=0;
    for(unsigned c=0;c<seenClientCount && at+120<cap;++c) {
        const ClientStat &s=seenClients[c];
        at+=snprintf(out+at,cap-at,"C%u pid=%d calls=%u fails=%u regs=%u",c,s.pid,s.calls,s.fails,s.regs);
        for(unsigned r=0;r<s.regs && r<kRegEvents && at+60<cap;++r)
            at+=snprintf(out+at,cap-at," reg(t%u,p%llx,r%x)=%x",s.reg[r].type,(unsigned long long)s.reg[r].port,s.reg[r].ref,s.reg[r].status);
        at+=snprintf(out+at,cap-at,"\n");
        for(unsigned k=0;k<s.sel6_distinct && k<8 && at+100<cap;++k)
            at+=snprintf(out+at,cap-at,"  sel6 args %llx %llx %llx: %u calls %u fails last %x\n",(unsigned long long)s.sel6_seen[k][0],(unsigned long long)s.sel6_seen[k][1],(unsigned long long)s.sel6_seen[k][2],s.sel6_calls[k],s.sel6_fails[k],s.sel6_status[k]);
        for(unsigned k=0;k<s.seq_count && at+90<cap;++k)
            at+=snprintf(out+at,cap-at,"  s6#%u %x %x %x -> %x [5820]=%x [5824]=%x\n",k,s.seq[k].a,s.seq[k].b,s.seq[k].c,s.seq[k].status,s.seq[k].done,s.seq[k].presented);
        unsigned n=0;
        for(unsigned sel=0;sel<kSelectors && at+40<cap;++sel) {
            if(!s.selector_calls[sel])continue;
            if(!n)at+=snprintf(out+at,cap-at,"  sel");
            at+=snprintf(out+at,cap-at," %u:%u/%u/%x",sel,s.selector_calls[sel],s.selector_fails[sel],s.selector_status[sel]);
            if(++n%6==0)at+=snprintf(out+at,cap-at,"\n  sel");
        }
        if(n)at+=snprintf(out+at,cap-at,"\n");
    }
    return at;
}
// split56: HakiOS's exact preference keys (darwin26-boot.md): BKNoWatchdogs, FBLaunchWatchdogScale=20,
// SBAutoLockTime=-1 (no auto-lock blanking) in com.apple.springboard; FBLaunchWatchdogScale=20 in com.apple.frontboard.
static const char kUkeSpringBoardPlist[]=
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
    "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
    "<plist version=\"1.0\">\n<dict>\n"
    "\t<key>BKNoWatchdogs</key>\n\t<true/>\n"
    "\t<key>FBDisableWatchdog</key>\n\t<true/>\n"
    "\t<key>FBLaunchWatchdogScale</key>\n\t<real>20</real>\n"
    "\t<key>SBAutoLockTime</key>\n\t<integer>-1</integer>\n"
    "\t<key>SBShowBatteryPercentage</key>\n\t<true/>\n"
    "\t<key>SBDisableAutoDim</key>\n\t<true/>\n"
    "\t<key>SBDontDimOrLockOnAC</key>\n\t<true/>\n"
    "\t<key>SBDisableIdleSleep</key>\n\t<true/>\n"
    "</dict>\n</plist>\n";
static const char kUkeFrontBoardPlist[]=
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
    "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
    "<plist version=\"1.0\">\n<dict>\n"
    "\t<key>FBDisableWatchdog</key>\n\t<true/>\n"
    "\t<key>FBLaunchWatchdogScale</key>\n\t<real>20</real>\n"
    "</dict>\n</plist>\n";
static const char kUkePurpleBuddyPlist[]=
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
    "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
    "<plist version=\"1.0\">\n<dict>\n"
    "\t<key>SetupDone</key>\n\t<true/>\n"
    "\t<key>SetupFinishedAllSteps</key>\n\t<true/>\n"
    "\t<key>SetupVersion</key>\n\t<integer>11</integer>\n"
    "\t<key>daemonizeNeedsToRun</key>\n\t<false/>\n"
    "</dict>\n</plist>\n";
static const char kUkePurpleBuddyNotBackedUpPlist[]=
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
    "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
    "<plist version=\"1.0\">\n<dict>\n"
    "\t<key>ShouldRunDiagnosticsMiniBuddy</key>\n\t<false/>\n"
    "\t<key>ShouldRunHSA2MiniBuddy</key>\n\t<false/>\n"
    "\t<key>ShouldRunKeychainSyncMiniBuddy</key>\n\t<false/>\n"
    "\t<key>ShouldRunMesaMiniBuddy</key>\n\t<false/>\n"
    "\t<key>ShouldRunPaymentMiniBuddy</key>\n\t<false/>\n"
    "\t<key>ShouldRunStandardMiniBuddy</key>\n\t<false/>\n"
    "\t<key>SilentICDPUpgrade</key>\n\t<false/>\n"
    "</dict>\n</plist>\n";
static const char kUkeManagedConfigurationPlist[]=
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
    "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
    "<plist version=\"1.0\">\n<dict>\n"
    "\t<key>LockdownActivationIndicatesCloudConfigurationAvailable</key>\n\t<false/>\n"
    "</dict>\n</plist>\n";
static const char kUkeMigrationPlist[]=
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
    "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
    "<plist version=\"1.0\">\n<dict>\n"
    "\t<key>LastSystemVersion</key>\n\t<string>23F84</string>\n"
    "\t<key>DMUserDataDisposition</key>\n\t<dict>\n"
    "\t\t<key>SyntheticDidUpgrade</key>\n\t\t<false/>\n"
    "\t\t<key>buildVersion</key>\n\t\t<string>23F84</string>\n"
    "\t</dict>\n"
    "</dict>\n</plist>\n";
// split63: offload software CoreAnimation: reduce motion + reduce transparency.
static const char kUkeAccessibilityPlist[]=
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
    "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
    "<plist version=\"1.0\">\n<dict>\n"
    "\t<key>ReduceMotionEnabled</key>\n\t<true/>\n"
    "\t<key>ReduceTransparency</key>\n\t<true/>\n"
    "\t<key>ReduceTransparencyEnabled</key>\n\t<true/>\n"
    "\t<key>ReduceMotionAutoplayMessagesEffects</key>\n\t<true/>\n"
    "</dict>\n</plist>\n";
static bool ukeWritePrefFile(const char *path,const char *body,unsigned len) {
    vfs_context_t ctx=vfs_context_create(NULL);
    if(!ctx)return false;
    vnode_t vp=NULL;
    errno_t err=vnode_open(path,(O_CREAT|FWRITE|O_NOFOLLOW),0644,0,&vp,ctx);
    if(err||!vp){
        printf("UKE: pref open %s err=%d\n",path,(int)err);
        if(vp)vnode_close(vp,0,ctx);
        vfs_context_rele(ctx);
        return false;
    }
    int resid=0;
    err=vn_rdwr(UIO_WRITE,vp,(caddr_t)body,(int)len,0,UIO_SYSSPACE,IO_UNIT|IO_NOAUTH,vfs_context_ucred(ctx),&resid,vfs_context_proc(ctx));
    {   // split58: make the file look like a native mobile preference (mobile:mobile 0600)
        struct vnode_attr va; VATTR_INIT(&va);
        VATTR_SET(&va, va_uid, 501); VATTR_SET(&va, va_gid, 501); VATTR_SET(&va, va_mode, 0600);
        const int sa=vnode_setattr(vp,&va,ctx);
        printf("UKE: pref chown %s err=%d\n",path,sa);
    }
    vnode_close(vp,FWRITE,ctx);
    vfs_context_rele(ctx);
    printf("UKE: pref write %s err=%d resid=%d\n",path,(int)err,resid);
    return err==0 && resid==0;
}
static bool ukePrefsDone=false;
static void ukeWriteSpringBoardNoWatchdogs(void) {
    if(ukePrefsDone)return;
    const bool a=ukeWritePrefFile("/private/var/mobile/Library/Preferences/com.apple.springboard.plist",kUkeSpringBoardPlist,(unsigned)(sizeof(kUkeSpringBoardPlist)-1));
    const bool b=ukeWritePrefFile("/private/var/mobile/Library/Preferences/com.apple.frontboard.plist",kUkeFrontBoardPlist,(unsigned)(sizeof(kUkeFrontBoardPlist)-1));
    const bool c=ukeWritePrefFile("/private/var/mobile/Library/Preferences/com.apple.purplebuddy.plist",kUkePurpleBuddyPlist,(unsigned)(sizeof(kUkePurpleBuddyPlist)-1));
    const bool d=ukeWritePrefFile("/private/var/mobile/Library/Preferences/com.apple.purplebuddy.notbackedup.plist",kUkePurpleBuddyNotBackedUpPlist,(unsigned)(sizeof(kUkePurpleBuddyNotBackedUpPlist)-1));
    const bool e=ukeWritePrefFile("/private/var/mobile/Library/Preferences/com.apple.managedconfiguration.notbackedup.plist",kUkeManagedConfigurationPlist,(unsigned)(sizeof(kUkeManagedConfigurationPlist)-1));
    const bool f=ukeWritePrefFile("/private/var/mobile/Library/Preferences/com.apple.migration.plist",kUkeMigrationPlist,(unsigned)(sizeof(kUkeMigrationPlist)-1));
    const bool g=ukeWritePrefFile("/private/var/mobile/Library/Preferences/com.apple.Accessibility.plist",kUkeAccessibilityPlist,(unsigned)(sizeof(kUkeAccessibilityPlist)-1));
    if(a&&b&&c&&d&&e&&f&&g)ukePrefsDone=true;
}
// split57: retry from a kernel thread starting at probe time so the plists land the moment OwnerData is mounted,
// long before launchd/cfprefsd/SpringBoard read preferences.
// split65: screen HUD on GOP scanout + process-name lookup (no hardcoded pids) + unmapped stub telemetry.
extern "C" uint64_t unixnu_unmapped_total __attribute__((weak_import));
extern "C" uint64_t unixnu_unmapped_last_lr __attribute__((weak_import));

#define UKE_HUD_ROWS 14
#define UKE_HUD_COLS_MAX 96
static char s_ukeHudLines[UKE_HUD_ROWS][UKE_HUD_COLS_MAX];
static unsigned s_ukeHudHead = 0;
static volatile uint32_t s_ukeHudLock = 0;
static volatile uint32_t s_ukeHudDrawBusy = 0;
static uint64_t s_ukeHudSec = 0;

static void ukeHudLock(void) {
    while(__sync_lock_test_and_set(&s_ukeHudLock,1U)) { __asm__ volatile("yield"); }
}
static void ukeHudUnlock(void) {
    __sync_lock_release(&s_ukeHudLock);
}
static void ukeHudPushLine(const char *s) {
    if(!s) return;
    ukeHudLock();
    char *dst=s_ukeHudLines[s_ukeHudHead];
    unsigned i=0;
    for(;s[i] && i<UKE_HUD_COLS_MAX-1;++i) dst[i]=(s[i]=='\n'||s[i]=='\r')?' ':s[i];
    dst[i]=0;
    s_ukeHudHead=(s_ukeHudHead+1)%UKE_HUD_ROWS;
    ukeHudUnlock();
}
static void ukeHudFmt(const char *fmt, ...) {
    char tmp[UKE_HUD_COLS_MAX];
    __builtin_va_list ap;
    __builtin_va_start(ap,fmt);
    vsnprintf(tmp,sizeof(tmp),fmt,ap);
    __builtin_va_end(ap);
    tmp[UKE_HUD_COLS_MAX-1]=0;
    ukeHudPushLine(tmp);
}
static bool ukeStrEq(const char *a,const char *b) {
    if(!a||!b) return false;
    while(*a && *b && *a==*b){++a;++b;}
    return *a==*b;
}
static int ukeFindPidByName(const char *name) {
    char buf[64];
    for(int pid=1;pid<8192;++pid) {
        buf[0]=0;
        proc_name(pid,buf,(int)sizeof(buf));
        buf[sizeof(buf)-1]=0;
        if(buf[0] && ukeStrEq(buf,name)) return pid;
    }
    return -1;
}

static const uint8_t s_ukeFont5x7[][5] = {
    {0x00, 0x00, 0x00, 0x00, 0x00}, {0x00, 0x00, 0x5F, 0x00, 0x00}, {0x00, 0x07, 0x00, 0x07, 0x00}, {0x14, 0x7F, 0x14, 0x7F, 0x14}, {0x24, 0x2A, 0x7F, 0x2A, 0x12},
    {0x23, 0x13, 0x08, 0x64, 0x62}, {0x36, 0x49, 0x55, 0x22, 0x50}, {0x00, 0x05, 0x03, 0x00, 0x00}, {0x00, 0x1C, 0x22, 0x41, 0x00}, {0x00, 0x41, 0x22, 0x1C, 0x00},
    {0x14, 0x08, 0x3E, 0x08, 0x14}, {0x08, 0x08, 0x3E, 0x08, 0x08}, {0x00, 0x50, 0x30, 0x00, 0x00}, {0x08, 0x08, 0x08, 0x08, 0x08}, {0x00, 0x60, 0x60, 0x00, 0x00},
    {0x20, 0x10, 0x08, 0x04, 0x02}, {0x3E, 0x51, 0x49, 0x45, 0x3E}, {0x00, 0x42, 0x7F, 0x40, 0x00}, {0x42, 0x61, 0x51, 0x49, 0x46}, {0x21, 0x41, 0x45, 0x4B, 0x31},
    {0x18, 0x14, 0x12, 0x7F, 0x10}, {0x27, 0x45, 0x45, 0x45, 0x39}, {0x3C, 0x4A, 0x45, 0x45, 0x30}, {0x01, 0x71, 0x09, 0x05, 0x03}, {0x36, 0x49, 0x49, 0x49, 0x36},
    {0x06, 0x49, 0x49, 0x29, 0x1E}, {0x00, 0x36, 0x36, 0x00, 0x00}, {0x00, 0x56, 0x36, 0x00, 0x00}, {0x00, 0x08, 0x14, 0x22, 0x41}, {0x14, 0x14, 0x14, 0x14, 0x14},
    {0x41, 0x22, 0x14, 0x08, 0x00}, {0x02, 0x01, 0x51, 0x09, 0x06}, {0x32, 0x49, 0x79, 0x41, 0x3E}, {0x7E, 0x11, 0x11, 0x11, 0x7E}, {0x7F, 0x49, 0x49, 0x49, 0x36},
    {0x3E, 0x41, 0x41, 0x41, 0x22}, {0x7F, 0x41, 0x41, 0x22, 0x1C}, {0x7F, 0x49, 0x49, 0x49, 0x41}, {0x7F, 0x09, 0x09, 0x09, 0x01}, {0x3E, 0x41, 0x49, 0x49, 0x7A},
    {0x7F, 0x08, 0x08, 0x08, 0x7F}, {0x00, 0x41, 0x7F, 0x41, 0x00}, {0x20, 0x40, 0x41, 0x3F, 0x01}, {0x7F, 0x08, 0x14, 0x22, 0x41}, {0x7F, 0x40, 0x40, 0x40, 0x40},
    {0x7F, 0x02, 0x0C, 0x02, 0x7F}, {0x7F, 0x04, 0x08, 0x10, 0x7F}, {0x3E, 0x41, 0x41, 0x41, 0x3E}, {0x7F, 0x09, 0x09, 0x09, 0x06}, {0x3E, 0x41, 0x51, 0x21, 0x5E},
    {0x7F, 0x09, 0x19, 0x29, 0x46}, {0x46, 0x49, 0x49, 0x49, 0x31}, {0x01, 0x01, 0x7F, 0x01, 0x01}, {0x3F, 0x40, 0x40, 0x40, 0x3F}, {0x71, 0x42, 0x4E, 0x02, 0x08},
    {0x04, 0x02, 0x01, 0x7F, 0x00}, {0x1F, 0x20, 0x40, 0x20, 0x1F}, {0x01, 0x02, 0x04, 0x08, 0x10}, {0x38, 0x44, 0x44, 0x44, 0x38}, {0x00, 0x7F, 0x41, 0x41, 0x00},
    {0x02, 0x04, 0x08, 0x10, 0x20}, {0x00, 0x41, 0x41, 0x7F, 0x00}, {0x04, 0x02, 0x01, 0x02, 0x04}, {0x40, 0x40, 0x40, 0x40, 0x40}, {0x00, 0x01, 0x02, 0x04, 0x00},
    {0x20, 0x54, 0x54, 0x54, 0x78}, {0x7F, 0x48, 0x44, 0x44, 0x38}, {0x38, 0x44, 0x44, 0x44, 0x20}, {0x38, 0x44, 0x44, 0x48, 0x7F}, {0x38, 0x54, 0x54, 0x54, 0x18},
    {0x08, 0x7E, 0x09, 0x01, 0x02}, {0x0C, 0x52, 0x52, 0x52, 0x3E}, {0x7F, 0x08, 0x04, 0x04, 0x78}, {0x00, 0x44, 0x7D, 0x40, 0x00}, {0x20, 0x40, 0x44, 0x3D, 0x00},
    {0x7F, 0x10, 0x28, 0x44, 0x00}, {0x00, 0x41, 0x7F, 0x40, 0x00}, {0x7C, 0x04, 0x18, 0x04, 0x78}, {0x7C, 0x08, 0x04, 0x04, 0x78}, {0x38, 0x44, 0x44, 0x44, 0x38},
    {0x7C, 0x14, 0x14, 0x14, 0x08}, {0x08, 0x14, 0x14, 0x18, 0x7C}, {0x7C, 0x08, 0x04, 0x04, 0x08}, {0x48, 0x54, 0x54, 0x54, 0x20}, {0x04, 0x3F, 0x44, 0x40, 0x20},
    {0x3C, 0x40, 0x40, 0x20, 0x7C}, {0x1C, 0x20, 0x40, 0x20, 0x1C}, {0x3C, 0x40, 0x30, 0x40, 0x3C}, {0x44, 0x28, 0x10, 0x28, 0x44}, {0x0C, 0x50, 0x50, 0x50, 0x3C},
    {0x44, 0x64, 0x54, 0x4C, 0x44}, {0x00, 0x08, 0x36, 0x41, 0x00}, {0x00, 0x00, 0x7F, 0x00, 0x00}, {0x00, 0x41, 0x36, 0x08, 0x00}, {0x10, 0x08, 0x08, 0x10, 0x08},
};

static void ukeHudFillRect(volatile uint32_t *base,uint64_t rowPixels,uint32_t maxH,uint32_t x0,uint32_t y0,uint32_t rw,uint32_t rh,uint32_t color) {
    uint64_t x1=(uint64_t)x0+rw,y1=(uint64_t)y0+rh;
    if(x1>rowPixels || y1>maxH) return;
    for(uint32_t y=y0;y<y1;++y) {
        volatile uint32_t *p=base+(uint64_t)y*rowPixels;
        for(uint32_t x=x0;x<x1;++x) p[x]=color;
    }
}
static void ukeHudDrawChar(volatile uint32_t *base,uint64_t rowPixels,uint32_t maxH,uint32_t x,uint32_t y,uint32_t sc,char ch,uint32_t color) {
    unsigned c=(unsigned char)ch;
    if(c<32U||c>126U) c='?';
    const uint8_t *g=s_ukeFont5x7[c-32U];
    for(uint32_t gx=0;gx<5;++gx) {
        uint8_t bits=g[gx];
        for(uint32_t gy=0;gy<7;++gy) {
            if(bits&(1U<<gy)) ukeHudFillRect(base,rowPixels,maxH,x+gx*sc,y+gy*sc,sc,sc,color);
        }
    }
}
static void ukeHudDrawText(volatile uint32_t *base,uint64_t rowPixels,uint32_t maxH,uint32_t x,uint32_t y,uint32_t sc,const char *s,uint32_t maxCols,uint32_t color) {
    uint32_t col=0;
    for(;*s && col<maxCols;++s,++col) {
        ukeHudDrawChar(base,rowPixels,maxH,x+col*6U*sc,y,sc,*s,color);
    }
}
static void ukeHudDraw(void) {
    if(__sync_lock_test_and_set(&s_ukeHudDrawBusy,1U)) return;
    uintptr_t va=(uintptr_t)native_legacy_gop_virtual;
    uint64_t bytes=(uint64_t)native_legacy_gop_bytes;
    uint32_t w=native_legacy_gop_width,h=native_legacy_gop_height;
    if(va && w && h && bytes) {
        uint32_t rowBytes=w*4U;
        PE_Video v={};
        if(!PE_current_console(&v) && v.v_rowBytes>=w*4U && v.v_rowBytes<=65536U) rowBytes=(uint32_t)v.v_rowBytes;
        uint32_t maxH=(uint32_t)(bytes/rowBytes);
        if(maxH>h) maxH=h;
        uint64_t rowPixels=rowBytes/4U;
        volatile uint32_t *fb=(volatile uint32_t *)va;
        uint32_t sc=(w>=1800U)?3U:2U;
        uint32_t cw=6U*sc, chh=8U*sc;
        uint32_t cols=(w>16U)?((w-12U)/cw):20U;
        if(cols>86U) cols=86U;
        if(cols<16U) cols=16U;
        uint32_t boxW=cols*cw+8U;
        if(boxW>w) boxW=w;
        uint32_t boxH=12U*chh+8U;
        uint32_t y0=(maxH>boxH+16U)?(maxH-boxH-16U):0U;
        ukeHudFillRect(fb,rowPixels,maxH,0U,y0,boxW,boxH,0x00101018U);
        char hdr[UKE_HUD_COLS_MAX];
        snprintf(hdr,sizeof(hdr),"UKE67 HUD t=%llus sc=%u w=%ux%u",(unsigned long long)s_ukeHudSec,(unsigned)sc,w,h);
        ukeHudDrawText(fb,rowPixels,maxH,4U,y0+2U,sc,hdr,cols,0x00FFD060U);
        uint64_t unTot=(&unixnu_unmapped_total)?(uint64_t)unixnu_unmapped_total:0ULL;
        uint64_t unLR=(&unixnu_unmapped_last_lr)?(uint64_t)unixnu_unmapped_last_lr:0ULL;
        char um[UKE_HUD_COLS_MAX];
        snprintf(um,sizeof(um),"UNMAP=%llu lr=%llx",(unsigned long long)unTot,(unsigned long long)unLR);
        ukeHudDrawText(fb,rowPixels,maxH,4U,y0+2U+chh,sc,um,cols,unTot?0x00FF8060U:0x0080FF80U);
        ukeHudLock();
        unsigned oldest=(s_ukeHudHead+UKE_HUD_ROWS-10U)%UKE_HUD_ROWS;
        for(uint32_t i=0;i<10U;++i) {
            const char *ln=s_ukeHudLines[(oldest+i)%UKE_HUD_ROWS];
            ukeHudDrawText(fb,rowPixels,maxH,4U,y0+4U+(i+2U)*chh,sc,ln,cols,0x00E8E8E8U);
        }
        ukeHudUnlock();
        // Top-left heartbeat block so even an empty log still shows live ticking.
        static const uint32_t beatColors[4]={0x00FFFFFFU,0x0040FF40U,0x00FFE040U,0x00FF4040U};
        ukeHudFillRect(fb,rowPixels,maxH,4U,4U,48U,20U,0x00000000U);
        ukeHudFillRect(fb,rowPixels,maxH,6U,6U,44U,16U,beatColors[s_ukeHudSec&3U]);
    }
    __sync_lock_release(&s_ukeHudDrawBusy);
}

extern "C" task_t proc_get_task_raw(proc_t);
static void ukeTaskCpuTicks(int pid,uint64_t *user,uint64_t *system) {
    *user=0;*system=0;
    if(pid<=0) return;
    proc_t p=proc_find(pid);
    if(!p)return;
    task_t t=proc_get_task_raw(p);
    if(t){
        struct task_absolutetime_info ai;
        mach_msg_type_number_t cnt=TASK_ABSOLUTETIME_INFO_COUNT;
        if(task_info(t,TASK_ABSOLUTETIME_INFO,(task_info_t)&ai,&cnt)==KERN_SUCCESS){*user=ai.total_user;*system=ai.total_system;}
    }
    proc_rele(p);
}
extern "C" unsigned ukeProbeThreadWaits(void *task_ptr, unsigned long long *ids, unsigned long long *wes, int *wrs,
    unsigned long long *upcs, unsigned long long *bts, unsigned stride, unsigned maxn);
extern "C" unsigned ukeProbeUserStacks(void *task_ptr, unsigned long long *ids, unsigned long long *fps,
    unsigned long long *sps, unsigned long long *pcs, unsigned long long *lrs,
    unsigned long long *uout, unsigned ustride, unsigned maxn);
extern "C" void native_legacy_trace_stats(void);
static void ukeTaskThreadsDump(int pid,const char *tag) {
    proc_t p=proc_find(pid);
    if(!p){ukeHudFmt("pid %d gone",(int)pid);return;}
    task_t t=proc_get_task_raw(p);
    if(!t){proc_rele(p);return;}
    static unsigned long long ids[32],wes[32],upcs[32],bts[32*12];
    static int wrs[32];
    static unsigned long long uids[64],ufps[64],usps[64],upcs2[64],ulrs[64],uout[64*16];
    unsigned n=ukeProbeThreadWaits((void*)t,ids,wes,wrs,upcs,bts,12,32);
    unsigned un=ukeProbeUserStacks((void*)t,uids,ufps,usps,upcs2,ulrs,uout,16,64);
    proc_rele(p);
    for(unsigned i=0;i<un;++i){
        const unsigned long long *a=&uout[i*16];
        printf("UKE UB %s id=%llu pc=%llx lr=%llx fp=%llx sp=%llx a=%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx\n",
            tag,uids[i],upcs2[i],ulrs[i],ufps[i],usps[i],
            a[0],a[1],a[2],a[3],a[4],a[5],a[6],a[7],a[8],a[9],a[10],a[11],a[12],a[13],a[14],a[15]);
    }
    uint64_t we0=0,we1=0;
    int wr0=0;
    for(unsigned i=0;i<n;++i){
        const unsigned long long *k=&bts[i*12];
        printf("UKE BT %s id=%llu we=%llx wr=%d st=%llx upc=%llx k=%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx,%llx\n",
            tag,ids[i],wes[i],wrs[i],k[2],upcs[i],k[0],k[1],k[2],k[3],k[4],k[5],k[6],k[7],k[8],k[9],k[10],k[11]);
        if(wes[i]!=0){
            if(we0==0){we0=wes[i];wr0=wrs[i];}
            else if(we1==0){we1=wes[i];}
        }
    }
    printf("UKE TH %s summary threads=%u we0=%llx we1=%llx\n",tag,n,(unsigned long long)we0,(unsigned long long)we1);
    if(n) ukeHudFmt("TH %s n=%u we0=%llx wr0=%d",tag,n,(unsigned long long)we0,wr0);
    if(we1) ukeHudFmt("TH %s we1=%llx",tag,(unsigned long long)we1);
}
static void ukePrefsThread(void *arg,wait_result_t) {
    (void)arg;
    ukeHudPushLine("prefs thread start");
    for(unsigned i=0;i<3000;++i) {
        ukeWriteSpringBoardNoWatchdogs();
        if(ukePrefsDone)break;
        IOSleep(200);
    }
    ukeHudFmt("prefs done=%d",ukePrefsDone?1:0);
    uint64_t lu=0,ls=0,lbu=0,lbs=0;
    int lastSb=-1,lastBb=-1;
    unsigned tick=0;
    for(;;){
        IOSleep(1000);
        ++tick;s_ukeHudSec=tick;
        int sbPid=ukeFindPidByName("SpringBoard"),bbPid=ukeFindPidByName("backboardd");
        if(sbPid!=lastSb || bbPid!=lastBb) {
            lu=ls=lbu=lbs=0;lastSb=sbPid;lastBb=bbPid;
            ukeHudFmt("procs sb=%d bb=%d",sbPid,bbPid);
            printf("UKE PROCS sb=%d bb=%d\n",sbPid,bbPid);
        }
        uint64_t u=0,s=0,bu=0,bs=0;
        ukeTaskCpuTicks(sbPid,&u,&s);
        ukeTaskCpuTicks(bbPid,&bu,&bs);
        if(tick%30U==0U){
            const uint64_t du=(u>=lu)?(u-lu):0,ds=(s>=ls)?(s-ls):0,pbu=(bu>=lbu)?(bu-lbu):0,pbs=(bs>=lbs)?(bs-lbs):0;
            printf("UKE CPU 30s: sb=%d:%llu/%llu bb=%d:%llu/%llu ticks\n",sbPid,
                (unsigned long long)du,(unsigned long long)ds,bbPid,(unsigned long long)pbu,(unsigned long long)pbs);
            ukeHudFmt("CPU30 sb %llu/%llu bb %llu/%llu",(unsigned long long)du,(unsigned long long)ds,(unsigned long long)pbu,(unsigned long long)pbs);
            lu=u;ls=s;lbu=bu;lbs=bs;
        }
        if(tick%5U==0U) native_legacy_trace_stats();
        if(tick==20U||tick==40U||tick==70U||tick==110U||tick==160U||tick==240U||tick==320U||(tick>=60U&&tick%15U==0U)){
            if(sbPid>0) ukeTaskThreadsDump(sbPid,"sb");
            if(bbPid>0) ukeTaskThreadsDump(bbPid,"bb");
        }
        ukeHudDraw();
    }
}
static void ukePrefsThreadStart(void) {
    static bool started=false;
    if(started)return;
    started=true;
    thread_t th=NULL;
    if(kernel_thread_start(ukePrefsThread,NULL,&th)!=KERN_SUCCESS)started=false;
}
void native_legacy_client_observed(IOReturn status,IOUserClient *client) {
    ukeWriteSpringBoardNoWatchdogs();
#if !__has_feature(ptrauth_calls)
    if(client && !status)interpose(client,native_legacy_client_pid);
#endif
    native_legacy_client_status=status;native_legacy_client_object=(uintptr_t)client;
    ukeHudFmt("disp client st=%x pid=%d",(unsigned)status,(int)native_legacy_client_pid);
    if(client)strlcpy(native_legacy_client_class,client->getMetaClass()->getClassName(),sizeof(native_legacy_client_class));
#if __has_feature(ptrauth_calls)
    // 24A446 fields come from the generated fixture, not the iOS 17 offsets.
    native_legacy_display_sample27("client-open");
#else
    {
        // Adoption state at the moment a client opens: the +0x1618 default
        // surface and the +0x1620 temporary one the original slot299 created.
        void *surface=nullptr,*temp=nullptr;uint32_t sid=0;
        const unsigned char *object=reinterpret_cast<const unsigned char *>(native_legacy_object);
        if(object) {
            memcpy(&surface,object+0x1618,sizeof(surface));
            memcpy(&temp,object+0x1620,sizeof(temp));
        }
        if(temp)memcpy(&sid,reinterpret_cast<const unsigned char *>(temp)+0x10,sizeof(sid));
        printf("UKE: display client status=%x pid=%d surface=%p temp=%p sid=%u\n",
            (unsigned)status,native_legacy_client_pid,surface,temp,(unsigned)sid);
    }
#endif
    native_legacy_client_checkpoint();
}
__attribute__((noinline)) bool native_legacy_gop_mapping_observed(IOService *object,IOMemoryMap *mapping,uint32_t width,uint32_t height) {
    if((uintptr_t)object!=native_legacy_object)panic("NativeLegacyDisplay: wrong mapping owner");
    native_legacy_gop_map=(uintptr_t)mapping;native_legacy_gop_virtual=mapping->getVirtualAddress();
    native_legacy_gop_physical=mapping->getPhysicalAddress();native_legacy_gop_bytes=mapping->getLength();
    native_legacy_gop_width=width;native_legacy_gop_height=height;
    if(boot_progress_pulse_anchor && !diagnosticAnchorMapping) {
        PE_Video anchorVideo={};
        if(!PE_current_console(&anchorVideo) && anchorVideo.v_depth==32 &&
           anchorVideo.v_rowBytes<=65536 &&
           anchorVideo.v_width==width && anchorVideo.v_height==height &&
           anchorVideo.v_baseAddr==mapping->getPhysicalAddress() && !anchorVideo.v_rotate) {
            mapping->retain();
            if(boot_progress_pulse_anchor(mapping->getVirtualAddress(),mapping->getLength(),width,height,
                (unsigned)anchorVideo.v_rowBytes))diagnosticAnchorMapping=mapping;
            else mapping->release();
        }
    }
    native_legacy_gop_mapping_checkpoint();
    unsigned enabled=0;PE_parse_boot_argn("offline-legacy-unit-scale",&enabled,sizeof(enabled));
    if(!enabled)return true;
    native_legacy_unit_scale_calls=native_legacy_unit_scale_calls+1;native_legacy_unit_scale_status=1;
    unsigned phase=0;PE_parse_boot_argn("offline-legacy-phase",&phase,sizeof(phase));
    PE_Video video={};
    // UI scale and panel mounting are independent of the GOP buffer layout.
    if(enabled<1 || enabled>3 || phase!=4 || unitScaleChosen || PE_current_console(&video) ||
       video.v_width!=width || video.v_height!=height || video.v_rotate ||
       mapping->getPhysicalAddress()!=video.v_baseAddr)return false;
    unitScaleChosen=IORegistryEntry::fromPath("/chosen",gIODTPlane);
    if(!unitScaleChosen || !publishOrMatchWord(unitScaleChosen,"display-scale",enabled,unitScaleAdded)) {
        finishUnitScalePolicy(false);return false;
    }
    // Older board trees omit the mounting angle. Preserve their upright GOP
    // convention, while honoring the angle already supplied by current ADTs.
    OSObject *property=unitScaleChosen->getProperty("display-rotation");
    uint32_t rotation=0;
    if(property) {
        OSData *data=OSDynamicCast(OSData,property);
        if(!data || data->getLength()!=sizeof(rotation)) {
            finishUnitScalePolicy(false);return false;
        }
        memcpy(&rotation,data->getBytesNoCopy(),sizeof(rotation));
        if(rotation>=360 || rotation%90!=0) {
            finishUnitScalePolicy(false);return false;
        }
    } else if(!publishOrMatchWord(unitScaleChosen,"display-rotation",rotation,unitRotationAdded)) {
        finishUnitScalePolicy(false);return false;
    }
    native_legacy_chosen_scale=enabled;native_legacy_chosen_rotation=rotation;
    native_legacy_unit_scale_status=0;
    IOLog("UKE: display mounting=%u deg scanout=%ux%u scale=%u\n",rotation,width,height,enabled);
    return true;
}
__attribute__((noreturn,noinline)) void native_legacy_backend_guard(unsigned slot,void *object,void *caller) {
    native_legacy_guard_slot=slot;native_legacy_guard_object=(uintptr_t)object;native_legacy_guard_caller=(uintptr_t)caller;
    panic("NativeLegacyDisplay: leaf=%u caller=%llx stage=%u PM=%u swap=%u/%u copy=%08x bytes=%llu retire=%u handoff=%u/%u",
      slot,(uint64_t)(uintptr_t)caller,native_legacy_stage,native_legacy_pm_stage,
      native_legacy_swap_validation_result,native_legacy_swap_validation_reason,
      (unsigned)native_legacy_transfer_status,native_legacy_transfer_bytes,native_legacy_retirement_calls,
      native_legacy_prepare_reason,native_legacy_prepare_attempts);
}
void native_legacy_display_probe(void);
void native_legacy_display_probe(void) {
    // The registration path and optional original-userclient inspection both
    // reach this boot-thread entry. Run class constructors only once; a second
    // postModLoad would attempt to register the same metaclasses again.
    if(native_legacy_stage)return;
    ukePrefsThreadStart();
    native_legacy_stage=1;void *handle=ukeClassBegin(g_kernel_kmod_info.name);
    if(!handle){native_legacy_display_checkpoint();return;}
    native_legacy_display_static_init();native_gop_presenter_static_init();native_legacy_meta_status=ukeClassEnd(handle);
    if(native_legacy_meta_status){native_legacy_display_checkpoint();return;}
    PE_Video video={};native_legacy_stage=2;
    if(PE_current_console(&video) || !video.v_baseAddr || !video.v_width || !video.v_height || video.v_depth!=32
        || video.v_rotate || video.v_width>16384 || video.v_height>16384 || video.v_rowBytes<video.v_width*4
        || video.v_rowBytes>UINT64_MAX/video.v_height){native_legacy_display_checkpoint();return;}
    IOService *display=native_legacy_display_allocate();native_legacy_object=(uintptr_t)display;
    if(!display){native_legacy_display_checkpoint();return;}
    native_legacy_object_size=display->getMetaClass()->getClassSize();
    native_legacy_parent_match=(display->metaCast("IOMobileFramebufferLegacy") && display->metaCast("IOMobileFramebuffer") && display->metaCast("IOService"));
    native_legacy_stage=3;native_legacy_init_result=display->init();
    unsigned phase=1;PE_parse_boot_argn("offline-legacy-phase",&phase,sizeof(phase));
    if(native_legacy_init_result && (phase==2 || phase==3 || phase==4)) {
        // IOSurface matches the real IOBSD resource, published by bsd_autoconf.
        // Retain this actual object until that normal lifecycle boundary.
        pendingLegacyDisplay=display;return;
    }
    native_legacy_stage=7;display->release();native_legacy_released=1;native_legacy_stage=8;
    native_legacy_display_checkpoint();
}
void native_legacy_display_late_probe(void);
extern void native_keystore_probe(void);
extern "C" void uke_video_probe(void);
extern void native_hid_input_probe(void);
extern "C" void uke_keyboard_probe(void) __attribute__((weak_import));
extern void native_virtio_input_probe(void);
extern void native_shared_window_probe(void);
extern void native_qemu_metal_publish(void);
// The GPU branch's board probes: sheng_gpu_power_probe is strong only with
// CONFIG_XNU_NATIVE_ADRENO; the stub archive supplies a weak no-op otherwise.
extern void sheng_cpufreq_probe(void);
extern void sheng_adsp_probe(void);
extern void uke_motion_hid_start(void);
extern void sheng_battery_probe(void);
extern void uke_audio_probe(void);
extern void uke_usb_probe(void);
extern void sheng_gpu_power_probe(void);
extern void native_touch_probe(void);
extern void sheng_buttons_probe(void);
extern "C" void uke_sleep_probe(void) __attribute__((weak_import));
extern void sheng_backlight_probe(void);
extern void uke_wpss_probe(void);
extern void uke_bluetooth_probe(void);
// The DPU track's read-only snapshot and controlled-pipe test (package/DpuProbe.cpp):
// a thread that waits for the firmware's scanout and then reads or (only with
// uke-dpu-test=<n>) briefly writes the live pipes. Default off.
extern "C" void native_dpu_probe(void);
// Default framebuffer surface bring-up (offline-legacy-default-surface=1).
// The original Legacy class reads the platform enable byte at +0x1780 and,
// when set, creates a temporary surface at +0x1620 in slot 299. Only the absent
// platform driver ever installs the default surface at +0x1618, so adopt the
// created surface there and let the original slot 174/242 produce the
// IOSurfaceID and Mach port name.
static void native_legacy_default_surface_state(IOService *display,unsigned mode) {
    const bool adopt=mode!=0;
    unsigned char *fb=reinterpret_cast<unsigned char *>(display);
    if(!fb)return;
    void *root=nullptr,*gate=nullptr,*workloop=nullptr,*surface=nullptr,*temp=nullptr,*region=nullptr;
    memcpy(&root,fb+0x1600,sizeof(root));
    memcpy(&gate,fb+0x1608,sizeof(gate));
    memcpy(&workloop,fb+0x1610,sizeof(workloop));
    memcpy(&surface,fb+0x1618,sizeof(surface));
    memcpy(&temp,fb+0x1620,sizeof(temp));
    memcpy(&region,fb+0x17c0,sizeof(region));
    uint32_t flag=fb[0x1780],width=0,height=0,format=0,planes=0,bpp=0,sid=0;
    memcpy(&width,fb+0x16b0,sizeof(width));
    memcpy(&height,fb+0x16b4,sizeof(height));
    memcpy(&format,fb+0x1700,sizeof(format));
    memcpy(&planes,fb+0x1704,sizeof(planes));
    memcpy(&bpp,fb+0x1708,sizeof(bpp));
    void *tempRegion=nullptr,*tempDescriptor=nullptr;
    if(temp) {
        memcpy(&sid,reinterpret_cast<unsigned char *>(temp)+0x10,sizeof(sid));
        memcpy(&tempRegion,reinterpret_cast<unsigned char *>(temp)+0x28,sizeof(tempRegion));
        memcpy(&tempDescriptor,reinterpret_cast<unsigned char *>(temp)+0x30,sizeof(tempDescriptor));
    }
    // The compositor's 0x1A22000-byte region is the surface allocation (0x1A13000) plus 0xF000; the mapping it
    // receives is the +0x30 descriptor, not +0x90. Log both descriptor lengths next to the allocation so the next
    // report can tell a short mapping from the compositor's own buffer.
    uint64_t tempDescriptorBytes=0,tempRegionBytes=0;
    if(tempDescriptor) tempDescriptorBytes=reinterpret_cast<IOMemoryDescriptor *>(tempDescriptor)->getLength();
    if(tempRegion) tempRegionBytes=reinterpret_cast<IOMemoryDescriptor *>(tempRegion)->getLength();
    // The adopted surface outlives the legacy display's stop: hold its memory descriptors so the compositor's
    // user mapping never points at freed pages (pmap_assert_free at the boot-log -> UI hand-off).
    if(tempRegion) reinterpret_cast<OSObject *>(tempRegion)->retain();
    if(tempDescriptor) reinterpret_cast<OSObject *>(tempDescriptor)->retain();
    IOLog("UKE: display surface root=%p gate=%p wl=%p surface=%p temp=%p region=%p flag=%u dims=%ux%u mode=%08x/%u/%u sid=%u mem=%p desc=%p descbytes=%llu regionbytes=%llu debugger=%u\n",
        root,gate,workloop,surface,temp,region,(unsigned)flag,(unsigned)width,(unsigned)height,
        (unsigned)format,(unsigned)planes,(unsigned)bpp,(unsigned)sid,tempRegion,tempDescriptor,
        (unsigned long long)tempDescriptorBytes,(unsigned long long)tempRegionBytes,
        (unsigned)PE_i_can_has_debugger(NULL));
    // Surface geometry the compositor maps: stride at +0x68, format at +0x80,
    // allocation at +0x90. Shown as the raw words so a wrong width cannot hide
    // the values, next to the GOP framebuffer geometry it is copied into.
    uint32_t fields[16]={};
    if(temp) for(unsigned k=0;k<16;++k) memcpy(&fields[k],reinterpret_cast<unsigned char *>(temp)+0x60+4*k,4);
    PE_Video gop={};PE_current_console(&gop);
    IOLog("UKE: surface fields +60 %08x %08x %08x %08x %08x %08x %08x %08x +80 %08x %08x %08x %08x %08x %08x %08x %08x gop=%ux%u rb=%u d=%u\n",
        fields[0],fields[1],fields[2],fields[3],fields[4],fields[5],fields[6],fields[7],
        fields[8],fields[9],fields[10],fields[11],fields[12],fields[13],fields[14],fields[15],
        (unsigned)gop.v_width,(unsigned)gop.v_height,(unsigned)gop.v_rowBytes,(unsigned)gop.v_depth);
    if(adopt && !surface && temp) {
        ((OSObject *)temp)->retain();
        memcpy(fb+0x1618,&temp,sizeof(temp));
        IOLog("UKE: display surface adopted surface=%p sid=%u\n",temp,(unsigned)sid);
    }
    // No guard page past the allocation: the descriptor's length is what the kernel memsets when it clears the
    // surface, and a page past the backing store has nothing behind it. gpucomp64 panicked exactly there
    // (_secure_memset+0x48, length 0x1A14000, far = base + 0x1A13000), so the length stays the allocation's.
    if(temp) {
        uint64_t allocation=0;
        memcpy(&allocation,reinterpret_cast<unsigned char *>(temp)+0x90,8);
        IOLog("UKE: surface allocation %llu\n",(unsigned long long)allocation);
    }
    // Opt-in CA mapping experiment (offline-legacy-default-surface=2): the surface's +0x30 descriptor is what the
    // display exports; the compositor's 0x1A22000-byte region is the allocation (0x1A13000) plus 0xF000. Map the
    // 32 MiB seed region instead so the compositor's trailer page is covered. Mode 1 keeps the adopted descriptor.
    if(temp && region && mode==2 && tempDescriptor!=region) {
        OSObject *mapping=reinterpret_cast<OSObject *>(region);
        mapping->retain();
        memcpy(reinterpret_cast<unsigned char *>(temp)+0x30,&region,sizeof(region));
        IOLog("UKE: surface mapping -> region %p bytes=%llu (mode 2)\n",region,
            (unsigned long long)reinterpret_cast<IOMemoryDescriptor *>(region)->getLength());
    }
}
void native_legacy_display_late_probe(void) {
    unsigned defaultSurface=0;
    PE_parse_boot_argn("offline-legacy-default-surface",&defaultSurface,sizeof(defaultSurface));
    native_keystore_probe();
    sheng_cpufreq_probe();
    sheng_gpu_power_probe();
    native_dpu_probe();
    native_touch_probe();
    sheng_buttons_probe();
    if (uke_sleep_probe) uke_sleep_probe();
    sheng_backlight_probe();
    uke_wpss_probe();
    uke_bluetooth_probe();
    uke_motion_hid_start();
    sheng_adsp_probe();
    sheng_battery_probe();
    uke_usb_probe();
    uke_audio_probe();
    native_hid_input_probe();
    if (uke_keyboard_probe) uke_keyboard_probe();
    native_virtio_input_probe();
    native_shared_window_probe();
    native_qemu_metal_publish();
    uke_video_probe();
    IOService *display=pendingLegacyDisplay;if(!display)return;pendingLegacyDisplay=nullptr;
    native_legacy_surface_status=OSKextLoadKextWithIdentifier("com.apple.iokit.IOSurface");
    OSDictionary *matching=IOService::nameMatching("IOCoreSurfaceRoot");
    IOService *surface=matching?IOService::waitForMatchingService(matching,5000000000ULL):nullptr;
    native_legacy_surface_found=surface!=nullptr;OSSafeReleaseNULL(surface);OSSafeReleaseNULL(matching);
    PE_Video video={};
    if(!native_legacy_surface_status && native_legacy_surface_found && !PE_current_console(&video)
        && video.v_baseAddr && video.v_width && video.v_height && video.v_depth==32
        && !video.v_rotate && video.v_width<=16384 && video.v_height<=16384
        && video.v_rowBytes>=video.v_width*4 && video.v_rowBytes<=UINT64_MAX/video.v_height) {
        native_legacy_video_base=video.v_baseAddr;native_legacy_video_bytes=video.v_rowBytes*video.v_height;
        // A real firmware framebuffer resource, with addresses and extent
        // obtained from the actual GOP handoff. It has no invented compatible,
        // display list, panel timing, GPU/fence completion or vendor registers.
        native_legacy_stage=4;IOPlatformDevice *nub=new IOPlatformDevice;
        native_legacy_nub=(uintptr_t)nub;bool nubAttached=false,nubStarted=false,attached=false,started=false;
        IORegistryEntry *displayTreeParent=nullptr;bool dtAttached=false;
        // IOPlatformDevice delegates compareName/getResources to its provider
        // as an IOPlatformExpert. IOResources cannot supply that vtable ABI.
        IOPlatformExpert *parent=OSDynamicCast(IOPlatformExpert,IOService::getPlatform());
        IODeviceMemory *memory=IODeviceMemory::withRange(video.v_baseAddr,video.v_rowBytes*video.v_height);
        OSArray *ranges=OSArray::withCapacity(1);
        if(nub && memory && ranges && parent && nub->init()) {
            ranges->setObject(memory);nub->setDeviceMemory(ranges);nub->setName("NativeGOPFramebuffer");
            // The generic GOP provider has no Apple panel properties. Supply
            // the board's physical DPI through NativeLegacyDisplay::getDotPitch;
            // the original MobileGestalt/SpringBoard use it to convert gesture
            // distances and velocities from millimetres to logical points.
            IORegistryEntry *chosen=IORegistryEntry::fromPath("/chosen",gIODTPlane);
            OSData *pitchData=chosen?OSDynamicCast(OSData,chosen->getProperty("display-dot-pitch")):nullptr;
            uint32_t pitch=0;
            if(pitchData && pitchData->getLength()==sizeof(pitch))memcpy(&pitch,pitchData->getBytesNoCopy(),sizeof(pitch));
            if(pitch>=50 && pitch<=1000 && nub->setProperty("dot-pitch",pitchData))
                IOLog("UKE: display physical pitch %u DPI from board ADT\n",pitch);
            OSSafeReleaseNULL(chosen);
            nubAttached=nub->attach(parent);if(nubAttached)nubStarted=nub->start(parent);
            if(nubStarted) {
                unsigned phase=0;PE_parse_boot_argn("offline-legacy-phase",&phase,sizeof(phase));
                if(phase==4) {
                    // This is the actually implemented GOP display subsystem,
                    // attached to its real IOPlatformDevice memory resource.
                    // No Apple/vendor compatible or panel timing is supplied.
                    displayTreeParent=IORegistryEntry::fromPath("/arm-io",gIODTPlane);
                    const char type[]="display-subsystem";OSData *data=OSData::withBytes(type,sizeof(type));
                    if(displayTreeParent && data && nub->setProperty("device_type",data)) {
                        nub->setName("gop-display",gIODTPlane);dtAttached=nub->attachToParent(displayTreeParent,gIODTPlane);
                    }
                    OSSafeReleaseNULL(data);native_legacy_dt_attached=dtAttached;
                }
                if(phase==3) {
                    IOService *presenter=native_gop_presenter_create();bool presenterAttached=false;
                    if(presenter && presenter->init() && (presenterAttached=presenter->attach(nub)) && presenter->start(nub)) {
                        // Explicit own transport service only. The incomplete
                        // original framebuffer backend is never published.
                        activeGOPPresenter=presenter;activeGOPNub=nub;nub=nullptr;nubAttached=false;nubStarted=false;
                    } else {if(presenterAttached)presenter->detach(nub);OSSafeReleaseNULL(presenter);}
                } else {
                    SInt32 score=0;native_legacy_probe_match=(phase!=4 || dtAttached) && display->probe(nub,&score)==display;
                    if(native_legacy_probe_match)attached=display->attach(nub);
                    if(attached){
                        if(defaultSurface) {
                            unsigned char *fb=reinterpret_cast<unsigned char *>(display);
                            // The original create_default_fb_surface asks the
                            // IOSurfaceRoot for PurpleGfxMem, which only the absent
                            // platform/GPU driver provides. Without it the surface's
                            // +0x28 stays null and layout_buffers faults at
                            // 0xfffffff00578d110. Seed the original region cache at
                            // +0x17c0 with a plain system-memory descriptor; the
                            // 0x80-aligned rows need about 27.6 MB.
                            IOBufferMemoryDescriptor *region=
                                IOBufferMemoryDescriptor::withCapacity(0x2000000,kIODirectionOutIn);
                            uint32_t format=0x42475241,planes=1,bpp=4;
                            memset(fb+0x1700,0,0x70);
                            memcpy(fb+0x1700,&format,sizeof(format));
                            memcpy(fb+0x1704,&planes,sizeof(planes));
                            memcpy(fb+0x1708,&bpp,sizeof(bpp));
                            fb[0x1748]=0;
                            if(region) {
                                // The original display's stop clears +0x1618 and drops its region reference when the
                                // UI takes over, while the compositor still maps the surface built over this region:
                                // keep our own reference so those pages are never freed under the mapping.
                                region->retain();
                                memcpy(fb+0x17c0,&region,sizeof(region));
                                fb[0x1780]|=1;
                                IOLog("UKE: default surface region=%p bytes=%llu\n",
                                    region,(unsigned long long)region->getLength());
                            } else {
                                IOLog("UKE: default surface region allocation failed; slot299 disabled\n");
                            }
                        }
                        native_legacy_stage=5;started=display->start(nub);native_legacy_start_result=started;
                    }
                    if(started && defaultSurface)native_legacy_default_surface_state(display,defaultSurface);
                    if(started && phase==4) {
                        activeLegacyDisplay=display;activeGOPNub=nub;native_legacy_stage=10;
                        {
                            unsigned gpu=0;PE_parse_boot_argn("sheng-fb-gpu",&gpu,sizeof gpu);
                            if(gpu==1) {
                                IOService *handoff=native_gop_presenter_create();
                                // Not a child of the display subsystem's node: the original display code enumerates that node's children (int-075/077:
                                // SpringBoard found no display and crashed with the presenter attached there, registered or not).
                                IOService *home=IOService::getResourceService();
                                bool handoffAttached=false;
                                if(handoff && home)native_gop_presenter_set_source(handoff,nub);
                                if(handoff && home && handoff->init() && (handoffAttached=handoff->attach(home)) && handoff->start(home))gpuHandoffPresenter=handoff;
                                else {if(handoffAttached)handoff->detach(home);OSSafeReleaseNULL(handoff);}
                            }
                        }
                        finishUnitScalePolicy(true);
                        prepareExternalDisplay(parent,displayTreeParent);
                        OSSafeReleaseNULL(displayTreeParent);
                        native_legacy_display_checkpoint();return;
                    }
                }
            }
        }
        native_legacy_stage=6;finishUnitScalePolicy(false);
        if(started)display->stop(nub);if(attached)display->detach(nub);
        if(dtAttached)nub->detachFromParent(displayTreeParent,gIODTPlane);
        if(nubStarted)nub->stop(parent);if(nubAttached)nub->detach(parent);
        OSSafeReleaseNULL(ranges);OSSafeReleaseNULL(memory);OSSafeReleaseNULL(nub);
        OSSafeReleaseNULL(displayTreeParent);
    }
    native_legacy_stage=7;display->release();native_legacy_released=1;native_legacy_stage=8;
    native_legacy_display_checkpoint();
}
}
