#!/usr/bin/env python3
"""Bind the owned GOP backend to the original IOMobileFramebufferLegacy of the iOS 26.5.2 (23F84) fileset.

The class ABI (vtable targets and diversities, instance size, field offsets, original bindings) comes from the reviewed fixture
legacy-display-23F84.json. The kernel is arm64e: every vtable entry of the owned subclass must carry the diversity the original
callers authenticate with, so every original slot is declared under a name whose discriminator is that slot's diversity. Original
code is bound at its fileset address plus the collection slide; no original instruction or vtable is changed.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from collections import Counter
from kernel_target import ARCH, IOS_VERSION, TRIPLE

if ARCH != 'arm64e' or IOS_VERSION.split('.')[0] != '26':
    raise SystemExit('This Legacy display builder only supports arm64e iOS 26 (23F84).')

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/native-legacy-display'
OUT.mkdir(parents=True, exist_ok=True)


UKE_FAST_INC = os.environ.get('UKE_FAST_INC', '') == '1'
_INC_CACHE = Path(os.environ.get('UKE_INC_CACHE_DIR', str(ROOT / 'build/.uke-inc-cache')))
_GOP_DIR = ROOT / 'drivers/GopFramebuffer'


def _inc_digest(extra=b''):
    h = hashlib.sha256()
    h.update(extra)
    return h.hexdigest()


def run(cmd, **kw):
    argv = [str(x) for x in cmd]
    # Incremental local fast-probe cache for nested build-arm-driver.py compiles.
    cached = None
    art = None
    if UKE_FAST_INC and 'build-arm-driver.py' in argv and '--' not in argv:
        name = argv[argv.index('build-arm-driver.py') + 1] if argv.index('build-arm-driver.py') + 1 < len(argv) else ''
        out_dir = ROOT / ('build/native-legacy-display' if name == 'NativeLegacyDisplay' else 'build/native-gop-presenter')
        art = out_dir / (name + '.o')
        driver_py = ROOT / 'scripts' / 'build-arm-driver.py'
        h = hashlib.sha256()
        h.update(b'driver:' + name + b'\0' + b'\0'.join(a.encode() for a in argv))
        h.update(Path(__file__).read_bytes())
        if driver_py.is_file():
            h.update(driver_py.read_bytes())
        if _GOP_DIR.is_dir():
            src_cpp = _GOP_DIR / (name + '.cpp')
            if src_cpp.is_file():
                h.update(src_cpp.read_bytes())
            for p in sorted(_GOP_DIR.glob('*.h')):
                if p.is_file():
                    h.update(p.name.encode() + b'\0' + p.read_bytes())
        key = h.hexdigest()
        cdir = _INC_CACHE / 'drivers'
        cdir.mkdir(parents=True, exist_ok=True)
        cached = cdir / (key + '.o')
        if cached.is_file():
            shutil.copyfile(cached, art)
            print(f'[uke-inc] driver {name} cache hit ({key[:10]})', flush=True)
            return ''
    out = subprocess.check_output(argv, timeout=300, **kw)
    if cached is not None and art is not None and art.is_file():
        shutil.copyfile(art, cached)
    return out


def require(v, why):
    if not v:
        raise SystemExit(why)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


sys.path.insert(0, str(ROOT / 'kits/XnuPrelink'))
ABI_PATH = Path(__file__).resolve().with_name('legacy-display-23F84.json')
abi = json.loads(ABI_PATH.read_text())
slide = int(abi['collection_slide'], 16)
# Original functions/data have fixed collection addresses. The upstream emitter
# recomputes each N_ABS BTI/B adapter branch after placing the native segments.
slots = [(int(t, 16), int(d, 16)) for t, d in abi['slots']]
D, R = abi['display'], abi['request']


def discriminator(name):
    """clang ptrauth_string_discriminator: SipHash-2-4 with the fixed key, modulo 0xffff, plus one."""
    mask = (1 << 64) - 1
    rotl = lambda x, b: ((x << b) | (x >> (64 - b))) & mask  # noqa: E731
    key = bytes([0xb5, 0xd4, 0xc9, 0xeb, 0x79, 0x10, 0x4a, 0x79, 0x6f, 0xec, 0x8b, 0x1b, 0x42, 0x87, 0x81, 0xd4])
    k0, k1 = struct.unpack('<2Q', key)
    v = [0x736f6d6570736575 ^ k0, 0x646f72616e646f6d ^ k1, 0x6c7967656e657261 ^ k0, 0x7465646279746573 ^ k1]

    def rounds(n):
        for _ in range(n):
            v[0] = (v[0] + v[1]) & mask; v[1] = rotl(v[1], 13) ^ v[0]; v[0] = rotl(v[0], 32)
            v[2] = (v[2] + v[3]) & mask; v[3] = rotl(v[3], 16) ^ v[2]
            v[0] = (v[0] + v[3]) & mask; v[3] = rotl(v[3], 21) ^ v[0]
            v[2] = (v[2] + v[1]) & mask; v[1] = rotl(v[1], 17) ^ v[2]; v[2] = rotl(v[2], 32)
    data = name.encode()
    full = len(data) & ~7
    for i in range(0, full, 8):
        m = struct.unpack_from('<Q', data, i)[0]
        v[3] ^= m; rounds(2); v[0] ^= m
    b = len(data) << 56 & mask
    for i, c in enumerate(data[full:]):
        b |= c << (8 * i)
    v[3] ^= b; rounds(2); v[0] ^= b; v[2] ^= 0xff; rounds(4)
    return (v[0] ^ v[1] ^ v[2] ^ v[3]) % 0xffff + 1


# Prototypes of the original slots the owned backend overrides or calls; every other slot is an opaque dispatch target.
PROTOTYPES = {
    'isMainDisplay': 'bool isMainDisplay()', 'getDotPitch': 'IOReturn getDotPitch(uint32_t *)',
    'getFramebufferID': 'uint32_t getFramebufferID()',
    'setDisplayMode': 'IOReturn setDisplayMode(uint32_t,uint32_t)',
    'readExternalMode': 'IOReturn readExternalMode(void *,uint32_t,uint32_t,const uint64_t *,uint32_t,void *,uint32_t)',
    'supportedFrameInfo': 'IOReturn supportedFrameInfo(uint32_t,uint32_t *,char *,uint32_t *)=0',
    'getDisplayDimensions': 'void getDisplayDimensions(uint32_t *,uint32_t *)', 'startHardware': 'bool startHardware()',
    'completionClock': 'uint64_t completionClock()',
    'kickSwapQueue': 'void kickSwapQueue()', 'completeCurrentSwap': 'void completeCurrentSwap()',
    'validateSwap': 'bool validateSwap(const OriginalLegacySwapRequest *)',
    'getRefreshAttributes': 'bool getRefreshAttributes(uint64_t *,bool)',
    'collectCompletionReports': 'IOReturn collectCompletionReports(uint32_t,void *,uint32_t *,uint32_t)=0',
    'applyStateRequest': 'int applyStateRequest(OriginalLegacyStateRequest *,bool)',
    # Swap_wait_gated calls it (this only, result logged) after a swap waited 5 s, then cancels its own queue.
    'cancelSwapsAfterTimeout': 'bool cancelSwapsAfterTimeout()',
    # Initializes optional family state and returns void; x0 is not an IOSurface result.
    'create_default_fb_surface': 'void create_default_fb_surface()'}
by_slot = {slot: name for name, slot in abi['methods'].items()}
# Every abstract method of the original class shares the pure-virtual stub target.
_pure_target = Counter(t for t, _ in slots).most_common(1)[0][0]
pure = {i for i, (t, _) in enumerate(slots) if t == _pure_target}
renames = []
for base, (name, suffix) in abi['names'].items():
    mangled = f'_ZN25IOMobileFramebufferLegacy{len(name)}{name}{suffix}'
    slot = abi['methods'].get(base) or int(base[len('opaque'):])
    require(discriminator(mangled) == slots[slot][1], f'Reviewed name {name} has the diversity of slot {slot}')
    renames.append(f'#define {base} {name}\n')
leaves = ' '.join(f'LEAF({i})' for i in abi['leaves'])
header = f'''// SPDX-License-Identifier: BSD-2-Clause-Patent
// Opaque ABI storage for the original iOS 26.5.2 (23F84) class, generated from {ABI_PATH.name}. Each original slot is declared
// under a name whose pointer-authentication discriminator is the original slot's diversity (the names below), so original
// callers authenticate the owned subclass's entries. Only qualified base prototypes may be called from source.
#pragma once
#include <IOKit/IOService.h>
#include <libkern/libkern.h>
extern "C" OSObject *native_legacy_default_surface_create(OSObject *,uint32_t,uint32_t);
struct OriginalLegacySwapRequest;
struct OriginalLegacyStateRequest {{uint32_t skipRequested,requested,skipPowered,powered;uint8_t changed;uint8_t pad[11];}};
static constexpr unsigned kLegacyVsyncClients={D['vsync_clients']};
static constexpr unsigned kRequestRect0={R['rect0']},kRequestRect1={R['rect1']},kRequestMasks={R['masks']},kRequestOptions={R['options']},kRequestDims={R['dims']},kRequestSurfaces={R['surfaces']};
#define NATIVE_LEGACY_LEAVES(LEAF) {leaves}
#define NATIVE_LEGACY_DEFAULT_SURFACE 1
#define NATIVE_LEGACY_CANCEL_SWAPS 1
#define NATIVE_LEGACY_BOOT_SCANOUT_REQUESTED 1
#define NATIVE_LEGACY_EXTERNAL_DISPLAY 1
#define NATIVE_LEGACY_SURFACE_ID 1
#define NATIVE_LEGACY_COMPLETION_CLOCK 1
static constexpr unsigned kLegacyDefaultSurface={D['default_surface']};
static constexpr unsigned kLegacyClientDefaultSurface={D['default_surface']-8};
static constexpr unsigned kLegacyDigitalState={D['digital_state']}, kLegacyHpdClients={D['hpd_clients']};
{''.join(renames)}class IOMobileFramebufferLegacy : public IOService {{
 OSDeclareAbstractStructors(IOMobileFramebufferLegacy)
 unsigned char originalPrivate[{abi['instance_size']}-sizeof(IOService)];
public:
 bool installDefaultSurface(uint32_t width,uint32_t height) {{
  auto self=reinterpret_cast<unsigned char *>(this);
  OSObject *root=nullptr,*surface=nullptr,*clientSurface=nullptr;
  memcpy(&surface,self+kLegacyDefaultSurface,sizeof(surface));
  memcpy(&clientSurface,self+kLegacyClientDefaultSurface,sizeof(clientSurface));
  if(surface && clientSurface)return true;
  memcpy(&root,self+{D['surface_root']},sizeof(root));
  if(!root)return false;
  if(!surface) {{
   surface=native_legacy_default_surface_create(root,width,height);
   if(!surface)return false;
   // Transfer the factory reference to the family; its stop path releases this field.
   memcpy(self+kLegacyDefaultSurface,&surface,sizeof(surface));
  }}
  if(!clientSurface) {{
   // +0x1868 is the persistent client default surface read by default_fb_surface (slot 344
   // via gate callback on slot 175) and the surface-port export (slot 246). The base class only
   // releases/clears it in stop; normally the absent platform driver installs it. Keep the
   // factory +1 reference so the original stop path's release balances it.
   clientSurface=native_legacy_default_surface_create(root,width,height);
   if(!clientSurface)return false;
   memcpy(self+kLegacyClientDefaultSurface,&clientSurface,sizeof(clientSurface));
   printf("uke-fb: client default surface %p installed at +0x1868\\n",clientSurface);
  }}
  return true;
 }}
 bool replaceDefaultSurface(uint32_t width,uint32_t height) {{
  auto self=reinterpret_cast<unsigned char *>(this);
  OSObject *previous=nullptr,*root=nullptr;
  uint32_t oldWidth=0,oldHeight=0;
  memcpy(&previous,self+kLegacyDefaultSurface,sizeof(previous));
  memcpy(&oldWidth,self+{D['width']},sizeof(oldWidth));
  memcpy(&oldHeight,self+{D['height']},sizeof(oldHeight));
  if(previous && oldWidth==width && oldHeight==height)return true;
  memcpy(&root,self+{D['surface_root']},sizeof(root));
  if(!root)return false;
  OSObject *surface=native_legacy_default_surface_create(root,width,height);
  if(!surface)return false;
  memcpy(self+kLegacyDefaultSurface,&surface,sizeof(surface));
  if(previous)previous->release();
  return true;
 }}
 void installBootDimensions(uint32_t width,uint32_t height) {{
  memcpy(reinterpret_cast<unsigned char *>(this)+{D['width']},&width,4);memcpy(reinterpret_cast<unsigned char *>(this)+{D['height']},&height,4);
 }}
 const OriginalLegacySwapRequest *pendingSwapRequest() const {{
  const OriginalLegacySwapRequest *request=nullptr;
  memcpy(&request,reinterpret_cast<const unsigned char *>(this)+{D['head']},sizeof(request));return request;
 }}
 const OriginalLegacySwapRequest *queuedAfter(const OriginalLegacySwapRequest *request) const {{
  if(!request)return nullptr;
  const OriginalLegacySwapRequest *next=nullptr;
  memcpy(&next,reinterpret_cast<const unsigned char *>(request)+{R['next']},sizeof(next));
  return next;
 }}
 // Tail queue: head {D['head']}, tail pointer {D['tail']}, each request's next {R['next']} and previous-link {R['prev']}; the head moves
 // to the current-swap slot {D['current']} for the original completion body.
 bool activateOnlyPendingSwap(const OriginalLegacySwapRequest *request) {{
  auto self=reinterpret_cast<unsigned char *>(this);
  auto bytes=reinterpret_cast<const unsigned char *>(request);
  const void *current=nullptr,*head=nullptr,*tail=nullptr,*next=nullptr,*previous=nullptr;
  memcpy(&current,self+{D['current']},8);memcpy(&head,self+{D['head']},8);memcpy(&tail,self+{D['tail']},8);
  if(!request || current || head!=request)return false;
  memcpy(&next,bytes+{R['next']},8);memcpy(&previous,bytes+{R['prev']},8);
  if(previous!=self+{D['head']})return false;
  if(next) {{
   const void *link=self+{D['head']};
   memcpy(const_cast<unsigned char *>(reinterpret_cast<const unsigned char *>(next))+{R['prev']},&link,8);
  }} else if(tail!=bytes+{R['next']})return false;
  memcpy(self+{D['current']},&request,8);
  if(next) {{memcpy(self+{D['head']},&next,8);}}
  else {{const void *empty=nullptr,*emptyTail=self+{D['head']};memcpy(self+{D['head']},&empty,8);memcpy(self+{D['tail']},&emptyTail,8);}}
  return true;
 }}
 void free() override;
 bool init(OSDictionary *properties=nullptr) override;
 IOReturn setProperties(OSObject *) override;
 void systemWillShutdown(IOOptionBits) override;
 IOService *probe(IOService *,SInt32 *) override;
 bool start(IOService *) override;
 void stop(IOService *) override;
 IOWorkLoop *getWorkLoop() const override;
 IOReturn newUserClient(task_t,void *,UInt32,IOUserClient **) override;
 IOReturn setPowerState(unsigned long,IOService *) override;
'''
for i in range(168, len(slots)):
    if i in by_slot:
        header += f' virtual {PROTOTYPES[by_slot[i]]};\n'
    elif i in pure:
        header += f' virtual __attribute__((noreturn)) void opaque{i}()=0;\n'
    else:
        header += f' virtual __attribute__((deprecated("Unclassified ABI: never call from source"))) void opaque{i}();\n'
header += f'}};\nstatic_assert(sizeof(IOMobileFramebufferLegacy)=={abi["instance_size"]},"Actual original instance extent");\n'
# split47 diagnostics: why activateOnlyPendingSwap refuses (retireSwap false -> latch loop).
_dh = str(D["head"]); _rn = str(R["next"])
if 'UKE: actFail' not in header:
    header = header.replace('if(!request || current || head!=request)return false;',
        'if(!request || current || head!=request){static unsigned ukeDbgAF1; if(ukeDbgAF1<10){ukeDbgAF1++;printf("UKE: actFail1 req=%p cur=%p head=%p\\n",request,current,head);}return false;}')
    header = header.replace('if(previous!=self+' + _dh + ')return false;',
        'if(previous!=self+' + _dh + '){static unsigned ukeDbgAF2; if(ukeDbgAF2<10){ukeDbgAF2++;printf("UKE: actFail2 prev=%p want=%p\\n",previous,self+' + _dh + ');}return false;}')
    header = header.replace('else if(tail!=bytes+' + _rn + ')return false;',
        'else if(tail!=bytes+' + _rn + '){static unsigned ukeDbgAF3; if(ukeDbgAF3<10){ukeDbgAF3++;printf("UKE: actFail3 tail=%p want=%p\\n",tail,bytes+' + _rn + ');}return false;}')
(OUT / 'OriginalLegacyFramebufferABI.h').write_text(header)
(OUT / 'LegacyDisplayOffsets27.h').write_text(
    '// Generated from the reviewed 23F84 original-class fixture.\n#pragma once\n' +
    ''.join(f'#define UKE_DISPLAY_{key.upper()} {value}u\n' for key, value in D.items()))
# split43 diagnostics: richer kick-path tracing (temporary).
_nd = ROOT / 'drivers/GopFramebuffer/NativeLegacyDisplay.cpp'
_src = _nd.read_text()
if 'UKE: kickSwapQueue' not in _src:
    _a = '    void kickSwapQueue() override {\n        armVsync();'
    if _a in _src:
        _src = _src.replace(_a, '    void kickSwapQueue() override {\n        {static unsigned ukeDbgKick; unsigned k=++ukeDbgKick; if(k<=12)printf("UKE: kickSwapQueue %u\\n",k);}\n        armVsync();', 1)
        print('diag kickSwapQueue injected', flush=True)
    _b = '    void kickOnce() {\n'
    if _b in _src:
        _src = _src.replace(_b, '    void kickOnce() {\n        {static unsigned ukeDbgOnce; unsigned k=++ukeDbgOnce; if(k<=60)printf("UKE: kickOnce %u bfp=%d lpm=%d bm=%d prim=%d trans=%d\\n",k,(int)bootFlipPending,(int)logicalPM,bootMapping?1:0,(int)primary,(int)transferred);}\n', 1)
        print('diag kickOnce injected', flush=True)
    _c = '        const OriginalLegacySwapRequest *request=pendingSwapRequest();\n        if(!request || !isValidated(request)){stat(4);return;}\n        if(presentNotDue(request))return;\n'
    _cr = '        const OriginalLegacySwapRequest *request=pendingSwapRequest();\n        if(!request || !isValidated(request)){static unsigned ukeDbgR4; if(ukeDbgR4<30){ukeDbgR4++;printf("UKE: kickOnce req-miss req=%p valid=%d\\n",request,request?(int)isValidated(request):0);} stat(4);return;}\n        if(presentNotDue(request)){static unsigned ukeDbgDue; if(ukeDbgDue<30){ukeDbgDue++;printf("UKE: kickOnce notdue\\n");} return;}\n        {static unsigned ukeDbgGo; if(ukeDbgGo<30){ukeDbgGo++;printf("UKE: kickOnce go req=%p\\n",request);}}\n'
    if _c in _src:
        _src = _src.replace(_c, _cr, 1)
        print('diag kickOnce branch injected', flush=True)
    _d = '        OSObject *surface=nullptr;\n        memcpy(&surface,reinterpret_cast<const unsigned char *>(request)+kRequestSurfaces,sizeof(surface));\n        if(!surface) {\n'
    _dr = '        OSObject *surface=nullptr;\n        memcpy(&surface,reinterpret_cast<const unsigned char *>(request)+kRequestSurfaces,sizeof(surface));\n        {static unsigned ukeDbgS; if(ukeDbgS<40){ukeDbgS++;printf("UKE: kickOnce surf=%p\\n",surface);}}\n        if(!surface) {\n'
    if _d in _src:
        _src = _src.replace(_d, _dr, 1)
        print('diag surf injected', flush=True)
    # split58: blank swaps (reason=5, surface=NULL) blacked the panel ~9-10 min in; keep the last frame instead.
    _bs = '        if(!surface) {\n            // Validated blank swap (all layers disabled over black): solid-fill the actual GOP.\n'
    _bsr = ('        if(!surface) {\n'
            '            { // split58: keep the last frame on screen; retire blank swaps without blacking the panel\n'
            '                static unsigned ukeBlankSkip; if(++ukeBlankSkip<=8)printf("UKE: blank skip %u req=%p\\n",ukeBlankSkip,request);\n'
            '                if(retireSwap(request,true,0)){transferred=false;timedKickDeferred=false;kickSwapQueue();}\n'
            '                return;\n'
            '            }\n'
            '            // Validated blank swap (all layers disabled over black): solid-fill the actual GOP.\n')
    if 'ukeBlankSkip' not in _src and _bs in _src:
        _src = _src.replace(_bs, _bsr, 1)
        print('fix blank skip injected', flush=True)
    _e = '        if(!surface->metaCast("IOSurface"))return;\n'
    _er = '        if(!surface->metaCast("IOSurface")){static unsigned ukeDbgMF; if(ukeDbgMF<20){ukeDbgMF++;printf("UKE: kickOnce meta-fail surf=%p\\n",surface);}return;}\n'
    if _e in _src:
        _src = _src.replace(_e, _er, 1)
        print('diag metafail injected', flush=True)
    _f = '            native_legacy_transfer_observed(kIOReturnNotReady,request,0);return;\n        }\n        // The diagnostic renderer repaints the page over the scanout until it is told the system owns the display; the GPU path needs that as much\n'
    _fr = '            native_legacy_transfer_observed(kIOReturnNotReady,request,0);return;\n        }\n        {static unsigned ukeDbgPost; if(ukeDbgPost<20){ukeDbgPost++;printf("UKE: kickOnce post-cond directOn=%d gpuBypass=%d latch=%p\\n",(int)directOn,(int)gpuBypass,(void*)latchRequest);}}\n        // The diagnostic renderer repaints the page over the scanout until it is told the system owns the display; the GPU path needs that as much\n'
    if _f in _src:
        _src = _src.replace(_f, _fr, 1)
        print('diag post-cond injected', flush=True)
    _g = '        if(directOn && !half && !gpuBypass && !latchRequest) {\n            const int slot=directSlot(surface,memory);\n            if(!gpuWrote(request,slot>=0?&directSlots[slot]:nullptr,&pendingE1)) {transferred=true;return;}\n'
    _gr = '        if(directOn && !half && !gpuBypass && !latchRequest) {\n            const int slot=directSlot(surface,memory);\n            {static unsigned ukeDbgDS; if(ukeDbgDS<10){ukeDbgDS++;printf("UKE: kickOnce direct slot=%d\\n",slot);}}\n            if(!gpuWrote(request,slot>=0?&directSlots[slot]:nullptr,&pendingE1)) {transferred=true;return;}\n'
    if _g in _src:
        _src = _src.replace(_g, _gr, 1)
        print('diag direct-slot injected', flush=True)
    _h = '        if(snapshotPin.deferFallbackKickIfActive())return;\n        if(!directToBoot())return;\n'
    _hr = '        if(snapshotPin.deferFallbackKickIfActive()){static unsigned ukeDbgSP; if(ukeDbgSP<10){ukeDbgSP++;printf("UKE: kickOnce snap-pin defer\\n");} return;}\n        if(!directToBoot()){static unsigned ukeDbgDB; if(ukeDbgDB<10){ukeDbgDB++;printf("UKE: kickOnce directToBoot false\\n");} return;}\n'
    if _h in _src:
        _src = _src.replace(_h, _hr, 1)
        print('diag snap/directToBoot injected', flush=True)
    # split48 diagnostics: identify which callback resets transferred / re-kicks after direct flip; whether latchTick and retireSwap run.
    if 'UKE: latchTick' not in _src:
        _lt = '    void latchTick() {\n#if defined(NATIVE_LEGACY_EXTERNAL_DISPLAY)\n'
        _ltr = '    void latchTick() {\n        {static unsigned ukeDbgLT; unsigned k=++ukeDbgLT; if(k<=12)printf("UKE: latchTick %u ext=%d req=%p\\n",k,(int)external,latchRequest);}\n#if defined(NATIVE_LEGACY_EXTERNAL_DISPLAY)\n'
        if _lt in _src:
            _src = _src.replace(_lt, _ltr, 1); print('diag latchTick injected', flush=True)
        _rs = '    bool retireSwap(const OriginalLegacySwapRequest *request,bool force,uint64_t confirmedTime=0) {\n'
        _rsr = _rs + '        {static unsigned ukeDbgRS; if(ukeDbgRS<12){ukeDbgRS++;printf("UKE: rsw force=%d req=%p\\n",(int)force,request);}}\n'
        if _rs in _src:
            _src = _src.replace(_rs, _rsr, 1); print('diag rsw injected', flush=True)
        _vs = '        if(!latchRequest && !stagedRequest && !snapshotPin.hasDeferredRetire()) {\n            transferred=false;\n            kickSwapQueue();\n        }\n'
        _vsr = '        if(!latchRequest && !stagedRequest && !snapshotPin.hasDeferredRetire()) {\n            {static unsigned ukeDbgVS; if(ukeDbgVS<12){ukeDbgVS++;printf("UKE: vsync unlock transfer\\n");}}\n            transferred=false;\n            kickSwapQueue();\n        }\n'
        if _vs in _src:
            _src = _src.replace(_vs, _vsr, 1); print('diag vsync injected', flush=True)
        _fs = '            clearStaged();\n            transferred=false;\n            kickSwapQueue();\n            return;\n'
        _fsr = '            clearStaged();\n            {static unsigned ukeDbgFS; if(ukeDbgFS<12){ukeDbgFS++;printf("UKE: flipStaged clear\\n");}}\n            transferred=false;\n            kickSwapQueue();\n            return;\n'
        if _fs in _src:
            _src = _src.replace(_fs, _fsr, 1); print('diag flipStaged injected', flush=True)
        _ea = '                        d->transferred=false;\n                        d->timedKickDeferred=false;\n                        d->kickSwapQueue();\n'
        _ear = '                        {static unsigned ukeDbgEA; if(ukeDbgEA<12){ukeDbgEA++;printf("UKE: pinEnd kick\\n");}}\n                        d->transferred=false;\n                        d->timedKickDeferred=false;\n                        d->kickSwapQueue();\n'
        if _ea in _src:
            _src = _src.replace(_ea, _ear, 1); print('diag endAction injected', flush=True)
        _eb = '            } else if(rel.rekick && !d->transferred) {\n                d->kickSwapQueue();\n'
        _ebr = '            } else if(rel.rekick && !d->transferred) {\n                {static unsigned ukeDbgEB; if(ukeDbgEB<12){ukeDbgEB++;printf("UKE: pinEnd rekick\\n");}}\n                d->kickSwapQueue();\n'
        if _eb in _src:
            _src = _src.replace(_eb, _ebr, 1); print('diag endAction rekick injected', flush=True)
        _ft = '    void finishTransfer(const OriginalLegacySwapRequest *request,bool force=false,uint64_t confirmedTime=0) {\n'
        _ftr = _ft + '        {static unsigned ukeDbgFT; if(ukeDbgFT<12){ukeDbgFT++;printf("UKE: finT force=%d req=%p\\n",(int)force,request);}}\n'
        if _ft in _src:
            _src = _src.replace(_ft, _ftr, 1); print('diag finishTransfer injected', flush=True)
        _tk = '        if(timedKickDeferred){timedKickDeferred=false;kickSwapQueue();}\n'
        _tkr = '        if(timedKickDeferred){static unsigned ukeDbgTK; if(ukeDbgTK<12){ukeDbgTK++;printf("UKE: timedKickDeferred kick\\n");} timedKickDeferred=false; kickSwapQueue();}\n'
        if _tk in _src:
            _src = _src.replace(_tk, _tkr, 1); print('diag timedKick injected', flush=True)
        _lr = '        if(!retireSwap(request,!blank,confirmedTime))return;\n'
        _lrr = '        {bool _ukeOk=retireSwap(request,!blank,confirmedTime); static unsigned ukeDbgLR; if(ukeDbgLR<12){ukeDbgLR++;printf("UKE: latch retire ok=%d\\n",(int)_ukeOk);} if(!_ukeOk)return;}\n'
        if _lr in _src:
            _src = _src.replace(_lr, _lrr, 1); print('diag latchRetire injected', flush=True)
    # split49 fix: this kernel's Adreno fence hooks are stubs (always return false = "absent"), but gpuWrote's address check
    # treats them as linked -> fence never "ready" -> transferred toggles every vsync, flip never latches (the 2M-kick loop).
    # Probe the hook once; if the surface fence query answers unknown, take the plain GOP path as the stub comment intends.
    _gw = '        if(!&native_adreno_surface_fence && !&native_adreno_fences_detail && !&native_adreno_fences) {\n'
    if 'ukeFenceProbe' not in _src and _gw in _src:
        _gwr = ('        static unsigned char ukeFenceProbe=0; if(!ukeFenceProbe){NativeAdrenoSurfaceFenceInfo _ukeTi; ukeFenceProbe=native_adreno_surface_fence(0,0,0,&_ukeTi)?1:2; printf("UKE: fence probe=%d\\n",(int)ukeFenceProbe);}\n'
                '        if(ukeFenceProbe==2 || (!&native_adreno_surface_fence && !&native_adreno_fences_detail && !&native_adreno_fences)) {\n')
        _src = _src.replace(_gw, _gwr, 1)
        print('fix gpuWrote fence probe injected', flush=True)
    # split50 diagnostics: dump VIG0/1 + CTL0 state at direct flip, and the surface geometry, to see why the picture is sheared/squashed.
    _fp = '        for(uint32_t pipe:pipes){mdp[(pipe+0x14)/4]=iova;mdp[(pipe+0x24)/4]=stride&0xffff;}\n'
    _fpr = _fp + ('        {static unsigned ukeDbgDpu; if(ukeDbgDpu<3){ukeDbgDpu++; for(unsigned ukeI=0;ukeI<2;++ukeI){const uint32_t b=ukeI?kVig[1]:panelLeftPipe; printf("UKE: VIG%u size=%08x xy=%08x out=%08x outxy=%08x src0=%08x st0=%08x fmt=%08x unpack=%08x op=%08x ubwc=%08x fetch=%08x\\n",ukeI,(unsigned)mdp[(b+0x00)/4],(unsigned)mdp[(b+0x08)/4],(unsigned)mdp[(b+0x0c)/4],(unsigned)mdp[(b+0x10)/4],(unsigned)mdp[(b+0x14)/4],(unsigned)mdp[(b+0x24)/4],(unsigned)mdp[(b+0x30)/4],(unsigned)mdp[(b+0x34)/4],(unsigned)mdp[(b+0x38)/4],(unsigned)mdp[(b+0x44)/4],(unsigned)mdp[(b+0x48)/4]);} printf("UKE: CTL0 l0=%08x l1=%08x top=%08x flush=%08x\\n",(unsigned)mdp[(kPanelCtl+0x00)/4],(unsigned)mdp[(kPanelCtl+0x04)/4],(unsigned)mdp[(kPanelCtl+0x14)/4],(unsigned)mdp[kCtlFlush/4]);}}\n')
    if 'ukeDbgDpu' not in _src and _fp in _src:
        _src = _src.replace(_fp, _fpr, 1); print('diag dpu-dump injected', flush=True)
    _sp = '                flip(directSlots[slot].iova,uint32_t(sourceStride));directBoot=false;\n'
    _spr = '                {static unsigned ukeDbgSs; if(ukeDbgSs<3){ukeDbgSs++;printf("UKE: swap surf %ux%u stride=%llu fmt=%08x planes=%u\\n",(unsigned)width,(unsigned)height,(unsigned long long)sourceStride,(unsigned)fourcc,(unsigned)planes);}}\n' + _sp
    if 'ukeDbgSs' not in _src and _sp in _src:
        _src = _src.replace(_sp, _spr, 1); print('diag surf-dump injected', flush=True)
    # split51 diagnostics: coarse 40x40 ASCII sample of the first direct-flipped surface, to see what the panel actually shows.
    _ap = '            if(slot>=0) {\n                if(phase1) {'
    _apr = ('            if(slot>=0) {\n'
            '                {static unsigned ukeDbgArt; if(ukeDbgArt<1 && memory && width>=64 && height>=64){ukeDbgArt++; const uint32_t GW=40,GH=40; for(uint32_t gy=0; gy<GH; ++gy){char line[64]; for(uint32_t gx=0; gx<GW; ++gx){uint32_t px=0; const uint64_t off=(uint64_t)((gy*2+1)*height)/(GH*2)*sourceStride + (uint64_t)((gx*2+1)*width)/(GW*2)*4; if(memory->readBytes(off,&px,4)!=4)px=0; const unsigned l=((px>>16)&255)+((px>>8)&255)+(px&255); line[gx]= l>96 ? \'#\' : \'.\';} line[GW]=0; printf("UKE PIC %s\\n", line);}}}\n'
            '                if(phase1) {')
    if 'ukeDbgArt' not in _src and _ap in _src:
        _src = _src.replace(_ap, _apr, 1); print('diag pic-ascii injected', flush=True)
    _nd.write_text(_src)
# split67: pure CPU present into GOP + persistent primary software vsync + retirement visibility.
if 'split67 GOP scanout' not in _src:
    _src = _nd.read_text()
    _edits67 = [
        (
            '        directOn=true;\n        __atomic_store_n(&gDirectDisplay,this,__ATOMIC_RELEASE);',
            '        uint32_t ukeOldSrc0=mdp?mdp[(panelLeftPipe+0x14)/4]:0;\n'
            '        directOn=false;\n'
            '        if(mdp && bootIova) flip(bootIova,bootStride);\n'
            '        __atomic_store_n(&gDirectDisplay,this,__ATOMIC_RELEASE);\n'
            '        printf("UKE split67 GOP scanout old_src0=%x boot_iova=%x stride=%u phys=%llx\\n",(unsigned)ukeOldSrc0,(unsigned)bootIova,(unsigned)bootStride,(unsigned long long)(bootMapping?bootMapping->getPhysicalAddress():0));'
        ),
        (
            '        if(!gpuBypass && native_legacy_gpu_offer(this,memory,sourceStride,width,height,copyFormat)) {',
            '        unsigned ukeCpuPresent=0;PE_parse_boot_argn("offline-legacy-cpu-present",&ukeCpuPresent,sizeof(ukeCpuPresent));\n'
            '        if(!gpuBypass && ukeCpuPresent!=1 && native_legacy_gpu_offer(this,memory,sourceStride,width,height,copyFormat)) {'
        ),
        (
            '        if(!vsyncTimer || vsyncArmed || !vsyncWanted())return;',
            '        if(!vsyncTimer || vsyncArmed || (!vsyncWanted() && !primary))return;'
        ),
        (
            '        if(!vsyncWanted()){native_legacy_vsync_observed(2,vsyncHz);return;}',
            '        if(!vsyncWanted() && !primary){native_legacy_vsync_observed(2,vsyncHz);return;}'
        ),
        (
            '        native_legacy_transfer_observed(kIOReturnSuccess,request,length);\n        finishTransfer(request,false,mach_absolute_time());',
            '        native_legacy_transfer_observed(kIOReturnSuccess,request,length);\n'
            '        {static unsigned ukeCpuDone; if(++ukeCpuDone<=10)printf("UKE CPU frame done=%u req=%p len=%llu\\n",ukeCpuDone,(const void*)request,(unsigned long long)length);}\n'
            '        finishTransfer(request,false,mach_absolute_time());'
        ),
        (
            '    void finishTransfer(const OriginalLegacySwapRequest *request,bool force=false,uint64_t confirmedTime=0) {\n',
            '    void finishTransfer(const OriginalLegacySwapRequest *request,bool force=false,uint64_t confirmedTime=0) {\n'
            '        {static unsigned ukeFinN; unsigned fn=++ukeFinN; if(fn<=10||(fn%30)==0)printf("UKE finishTransfer n=%u req=%p force=%d\\n",fn,(const void*)request,(int)force);}\n'
        ),
    ]
    for _i, (_o, _n) in enumerate(_edits67):
        if _src.count(_o) != 1:
            raise SystemExit(f'split67 anchor {_i} count={_src.count(_o)} (expected 1)')
        _src = _src.replace(_o, _n, 1)
    _nd.write_text(_src)
    print('split67 display CPU-present/vsync edits injected (6/6)', flush=True)
print(run(['python3', ROOT / 'scripts/build-arm-driver.py', 'NativeLegacyDisplay'], text=True), end='')


def macho(data):
    """Load commands, segments and sections of an arm64e relocatable object."""
    magic, cpu, _, _, count = struct.unpack_from('<5I', data)
    require(magic == 0xfeedfacf and cpu == 0x100000c, 'arm64 Mach-O object')
    commands, segments, offset = [], [], 32
    for _ in range(count):
        command, size = struct.unpack_from('<2I', data, offset)
        commands.append((command, offset, size))
        if command == 0x19:
            nsects = struct.unpack_from('<I', data, offset + 64)[0]
            sections = []
            for i in range(nsects):
                at = offset + 72 + 80 * i
                va, length, fileoff = struct.unpack_from('<QQI', data, at + 32)
                sections.append({'name': data[at:at + 16].rstrip(b'\0').decode(), 'va': va, 'size': length,
                                 'fileoff': fileoff, 'command_offset': at})
            segments.append({'sections': sections})
        offset += size
    return {'commands': commands, 'segments': segments}


obj = OUT / 'NativeLegacyDisplay.o'
raw = obj.read_bytes()
image = macho(raw)
st = next(p for c, p, _ in image['commands'] if c == 2)
sy, count, strings, _ = struct.unpack_from('<4I', raw, st + 8)
symbols = []
for i in range(count):
    ix, kind, section, _, va = struct.unpack_from('<IBBHQ', raw, sy + i * 16)
    symbols.append((raw[strings + ix:raw.index(b'\0', strings + ix)].decode(), va, kind))
vtable = next(va for name, va, _ in symbols if name == '__ZTV19NativeLegacyDisplay')
entries = {}
for segment in image['segments']:
    for sec in segment['sections']:
        if sec['va'] <= vtable < sec['va'] + sec['size']:
            ro, rc = struct.unpack_from('<2I', raw, sec['command_offset'] + 56)
            for i in range(rc):
                offset, bits = struct.unpack_from('<2I', raw, ro + i * 8)
                # extern, 8 bytes, ARM64_RELOC_AUTHENTICATED_POINTER
                if bits >> 27 & 1 and bits >> 25 & 3 == 3 and bits >> 28 == 11:
                    word = struct.unpack_from('<Q', raw, sec['fileoff'] + offset)[0]
                    entries[sec['va'] + offset] = (symbols[bits & 0xffffff][0], word)
compiled = [entries.get(vtable + 16 + i * 8) for i in range(len(slots))]
require(all(compiled) and vtable + 16 + len(slots) * 8 not in entries, f'Exact owned {len(slots)}-entry vtable')
for i, (name, word) in enumerate(compiled):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == slots[i][1],
            f'Slot {i} ({name}) signed with IA, address diversity and the original diversity {slots[i][1]:#x}')
family = range(0xfffffff009d2c520, 0xfffffff009d4da88)
bindings = {name: int(va, 16) + slide for name, va in abi['bindings'].items()}
owned, native = [], []
for i, (name, _) in enumerate(compiled):
    if name.startswith(('__ZN19NativeLegacyDisplay', '__ZNK19NativeLegacyDisplay')):
        owned.append(i)
    elif '25IOMobileFramebufferLegacy' in name:
        require(i not in pure, f'No unresolved original abstract target at slot {i}')
        require(bindings.get(name, slots[i][0] + slide) == slots[i][0] + slide, 'One original address per name')
        bindings[name] = slots[i][0] + slide
    else:
        require(i < 168 and slots[i][0] not in family, f'Slot {i} ({name}) is inherited unchanged by the original family')
        native.append(i)
require(pure <= set(owned), 'Every original abstract slot is implemented by the owned backend')
undefined = {n for n, _, k in symbols if k == 1 and 'IOMobileFramebufferLegacy' in n}
require(undefined <= set(bindings), 'Every original-class import is bound: ' + ', '.join(sorted(undefined - set(bindings))))

asm = OUT / 'original-bindings.S'
# Absolute symbols get no fixup: a pointer to one is neither signed nor moved. Every original function is therefore reached through
# an owned stub in kernel text (the vtable signs and moves it like any native code), whose branch lands on the original. Data
# symbols are reached through GOT entries, which keep their absolute value.
DATA = {'__ZN25IOMobileFramebufferLegacy10gMetaClassE', '__ZTV25IOMobileFramebufferLegacy'}
text, addresses = '.text\n.p2align 2\n', ''
for name, va in sorted(bindings.items()):
    target = f'{va:#x}'
    if name in DATA:
        # Reached through GOT entries: plain pointers that the emitter does not move.
        addresses += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        # The absolute target lives in the other object, so the branch stays a relocation the linker resolves.
        addresses += f'.globl {name}.original\n.set {name}.original, {target}\n'
        text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
asm.write_text(text)
(OUT / 'original-addresses.S').write_text(addresses)
sdk = run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', asm, '-o', OUT / 'original-bindings.o'])
run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', OUT / 'original-addresses.S', '-o', OUT / 'original-addresses.o'])
# llvm-objcopy: the Linux toolchain's LLVM on this host, Homebrew's on macOS.
llvm = Path(os.environ.get('UNIXNU_TOOLCHAIN', '/opt/unixnu-linux')) / 'llvm/bin'
if not (llvm / 'llvm-objcopy').is_file():
    found = shutil.which('llvm-objcopy')
    llvm = Path(found).parent if found else Path(run(['brew', '--prefix', 'llvm'], text=True).strip()) / 'bin'
late = OUT / 'NativeLegacyDisplay.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp', obj, late])

# The board probe and the owned support code, compiled with the kernel's own C++ flags.
r = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))
KITS = ROOT / 'kits/uke'


def run_compile(cmd, cwd, name):
    """Compile one probe; cached by command + source content when UKE_FAST_INC=1."""
    argv = [str(x) for x in cmd]
    dst = Path(argv[argv.index('-o') + 1]) if '-o' in argv else None
    cached = None
    if UKE_FAST_INC and dst is not None:
        key_h = hashlib.sha256(b'\0'.join(a.encode() for a in argv))
        src_files = [Path(a) for a in argv if a.endswith(('.cpp', '.c')) and Path(a).is_file()]
        for sp in src_files:
            key_h.update(sp.read_bytes())
        abi_hdr = OUT / 'OriginalLegacyFramebufferABI.h'
        if abi_hdr.is_file():
            key_h.update(abi_hdr.read_bytes())
        cdir = _INC_CACHE / 'objects'
        cdir.mkdir(parents=True, exist_ok=True)
        cached = cdir / (key_h.hexdigest() + '.o')
        if cached.is_file():
            shutil.copyfile(cached, dst)
            print(f'[uke-inc] {name} .o cache hit ({key_h.hexdigest()[:10]})', flush=True)
            return
    result = subprocess.run(argv, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        log = OUT / (name + '.compile.log')
        log.write_text(result.stdout)
        raise SystemExit(f'{name}: compile failed\n{result.stdout[-6000:]}')
    if cached is not None and dst is not None and dst.is_file():
        shutil.copyfile(dst, cached)


def compile_cpp(src, dst, extra=()):
    cmd, args, i = [], r['arguments'], 0
    while i < len(args):
        value = args[i]
        if value == r['file']:
            cmd.append(str(src))
        elif value == '-o':
            cmd += ['-o', str(dst)]
            i += 1
        elif value in ('-MF', '-MT', '-MJ'):
            i += 1
        elif value == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W'):
            cmd.append(value)
        i += 1
    cmd += ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-unused-private-field', '-Wno-unnecessary-virtual-specifier', '-Wno-c99-designator',
            '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion', '-I', str(ROOT / '.cache/xnu-work/osfmk'), *extra]
    run_compile(cmd, r['directory'], Path(dst).stem)


print(run(['python3', ROOT / 'scripts/build-arm-driver.py', 'NativeGOPPresenter'], text=True), end='')
gop = ROOT / 'build/native-gop-presenter'
gop_late = gop / 'NativeGOPPresenter.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_NativeGOPPresenter.cpp',
     gop / 'NativeGOPPresenter.o', gop_late])

def compile_kernel_c(src, dst):
    """Compile a pure C probe helper using XNU's own kernel C recipe (startup.o.json)."""
    recipe = ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json'
    if not recipe.is_file():
        raise SystemExit('kernel C recipe missing (expected before archives run): ' + str(recipe))
    rec = json.loads(recipe.read_text().strip().rstrip(','))
    args, i = [], 0
    src_name = Path(rec['file']).name
    while i < len(rec['arguments']):
        value = rec['arguments'][i]
        if value in ('-MF', '-MT', '-MJ') and i + 1 < len(rec['arguments']):
            i += 2
            continue
        if value == '-o' and i + 1 < len(rec['arguments']):
            args += ['-o', str(dst)]
            i += 2
            continue
        if value == '-Xclang' and i + 1 < len(rec['arguments']) and rec['arguments'][i + 1].startswith('-W'):
            i += 2
            continue
        if value == '-c':
            i += 1
            continue
        if value == rec['file'] or (not value.startswith('-') and Path(value).name == src_name):
            args += ['-c', str(src)]
            i += 1
            continue
        if value.startswith('-W'):
            i += 1
            continue
        args.append(value)
        i += 1
    if str(src) not in args:
        args += ['-c', str(src)]
    if str(dst) not in args:
        args += ['-o', str(dst)]
    args += ['-Wno-error']
    run_compile(args, Path(rec['directory']), Path(dst).stem)


compile_cpp(KITS / 'LegacyDisplayProbe.cpp', OUT / 'LegacyDisplayProbe.o', ('-I', str(OUT)))
compile_kernel_c(KITS / 'ProbeThreadWaits.c', OUT / 'ProbeThreadWaits.o')
compile_cpp(KITS / 'DisplayCallTrace27.cpp', OUT / 'DisplayCallTrace27.o', ('-I', str(OUT)))
support = OUT / 'LegacyDisplaySupport23.cpp'
support.write_text('''// SPDX-License-Identifier: BSD-2-Clause-Patent
// Generated by build-native-legacy-display-23f84.py. The iOS 26.5.2 (23F84) IOSurface has no allocation-size getter: bound the copy by the
// surface's memory descriptor instead. Board probes not yet built for 23F84 start nothing.
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
extern "C" IOMemoryDescriptor *native_legacy_surface_descriptor(OSObject *);
extern "C" OSObject *native_legacy_surface_create(OSObject *,void *,OSDictionary *);
extern "C" uint64_t native_legacy_surface_width(OSObject *),native_legacy_surface_height(OSObject *);
extern "C" uint64_t native_legacy_surface_stride(OSObject *);
extern "C" uint32_t native_legacy_surface_format(OSObject *),native_legacy_surface_planes(OSObject *);
extern "C" uint32_t native_legacy_surface_id(OSObject *);
extern "C" OSObject *native_legacy_default_surface_create(OSObject *root,uint32_t width,uint32_t height) {
    if(!root || !width || !height || width>16384 || height>16384)return nullptr;
    const uint64_t stride=(uint64_t(width)*4+127)&~uint64_t(127);
    const uint64_t bytes=(stride*height+4095)&~uint64_t(4095);
    OSDictionary *properties=OSDictionary::withCapacity(6);
    if(!properties)return nullptr;
    const char *keys[]={"IOSurfaceWidth","IOSurfaceHeight","IOSurfaceBytesPerRow",
                        "IOSurfaceBytesPerElement","IOSurfacePixelFormat","IOSurfaceAllocSize"};
    const uint64_t values[]={width,height,stride,4,0x42475241,bytes};
    bool valid=true;
    for(unsigned i=0;i<6 && valid;++i) {
        OSNumber *number=OSNumber::withNumber(values[i],64);
        valid=number && properties->setObject(keys[i],number);
        if(number)number->release();
    }
    OSObject *surface=valid?native_legacy_surface_create(root,nullptr,properties):nullptr;
    properties->release();
    if(!surface){printf("uke-fb: default surface factory failed\\n");return nullptr;}
    // The create path applies all properties and owns the backing store: the display driver calls
    // IOSurface::create(properties) and uses the result directly, so there is no separate allocate step.
    IOMemoryDescriptor *memory=native_legacy_surface_descriptor(surface);
    valid=memory && memory->getLength()>=bytes &&
          native_legacy_surface_width(surface)==width && native_legacy_surface_height(surface)==height &&
          native_legacy_surface_stride(surface)==stride && native_legacy_surface_format(surface)==0x42475241 &&
          native_legacy_surface_planes(surface)==0;
    printf("uke-fb: default surface %p valid %u %ux%u stride %llu bytes %llu\\n",
           surface,valid,width,height,stride,bytes);
    if(!valid){surface->release();return nullptr;}
    return surface;
}
extern "C" uint64_t native_legacy_surface_allocation(OSObject *surface) {
    IOMemoryDescriptor *memory=native_legacy_surface_descriptor(surface);return memory?memory->getLength():0;
}
// The board diagnostic page is not drawn on iOS 26: the keystore service's extension rows go nowhere.
extern "C" {char boot_progress_ext[8][48];}
// No boot progress animation runs on iOS 26: the scanout is always free and no pulse anchors to the framebuffer.
extern "C" int boot_progress_prepare_scanout(void) {return 1;}
extern "C" void boot_progress_cancel_scanout(void) {}
extern "C" void boot_progress_stage(const char *) {}
extern "C" int boot_progress_pulse_anchor(uintptr_t,uint64_t,unsigned,unsigned,unsigned) {return 0;}
''')
compile_cpp(support, OUT / 'LegacyDisplaySupport23.o')
stubs = OUT / 'LegacyDisplayProbeStubs23.cpp'
stubs.write_text('''// SPDX-License-Identifier: BSD-2-Clause-Patent
// Generated by build-native-legacy-display-23f84.py: the iOS 26.5.2 (23F84) first-console kernel has no
// board probes for the other subsystems yet, so the Legacy display probe starts nothing there. The Adreno
// fence/trace hooks answer as absent so the display backend takes its plain GOP presentation path.
#include <stdint.h>
#define WEAK __attribute__((weak))
extern "C" {
WEAK void uke_video_probe(void) {}
WEAK void native_dpu_probe(void) {}
void uke_keyboard_probe(void) {}
WEAK void native_keystore_probe(void) {}
WEAK void native_hid_input_probe(void) {}
WEAK void sheng_cpufreq_probe(void) {}
WEAK void sheng_adsp_probe(void) {}
WEAK void uke_motion_hid_start(void) {}
WEAK void sheng_battery_probe(void) {}
WEAK void uke_audio_probe(void) {}
WEAK void sheng_gpu_power_probe(void) {}
WEAK void native_touch_probe(void) {}
WEAK void sheng_buttons_probe(void) {}
WEAK void uke_wpss_probe(void) {}
WEAK void uke_bluetooth_probe(void) {}
WEAK void native_virtio_input_probe(void) {}
WEAK void native_shared_window_probe(void) {}
WEAK void native_qemu_metal_publish(void) {}
int native_gpu_trace_enabled(void) { return 0; }
void native_gpu_trace_record(uint32_t event, uint32_t pid, const uint64_t *values, uint32_t count) {
    (void)event; (void)pid; (void)values; (void)count;
}
WEAK uint32_t native_gpu_trace_snapshot(void *out, uint32_t bytes) { (void)out; (void)bytes; return 0; }
bool native_adreno_fences(uint32_t *submitted, uint32_t *retired) {
    if (submitted) *submitted = 0;
    if (retired) *retired = 0;
    return false;
}
bool native_adreno_fences_detail(uint32_t *a, uint32_t *b, uint32_t *c) {
    (void)a; (void)b; (void)c; return false;
}
bool native_adreno_scanout_fences_detail(uint32_t *a, uint32_t *b, uint32_t *c, const uint32_t *d) {
    (void)a; (void)b; (void)c; (void)d; return false;
}
bool native_adreno_take_scanout_fence(uint32_t a, uint32_t b, uint32_t c, uint32_t d, void *fence) {
    (void)a; (void)b; (void)c; (void)d; (void)fence; return false;
}
unsigned native_adreno_poll_scanout_fence(const void *fence) { (void)fence; return 0; }
bool native_adreno_surface_fence(uint64_t first, uint64_t middle, uint64_t last, void *info) {
    (void)first; (void)middle; (void)last; (void)info; return false;
}
void native_adreno_register_display_wake(void (*callback)(void *), void *ctx) {
    (void)callback; (void)ctx;
}
void native_adreno_arm_display_watch(uint32_t r0, uint32_t r1, uint32_t global, bool useSurface) {
    (void)r0; (void)r1; (void)global; (void)useSurface;
}
void native_adreno_disarm_display_watch(void) {}
}
''')
compile_cpp(stubs, OUT / 'LegacyDisplayProbeStubs23.o')

archive = OUT / 'libNativeLegacyDisplay.late.a'
archive.unlink(missing_ok=True)
objects = [late, OUT / 'original-bindings.o', OUT / 'original-addresses.o', OUT / 'LegacyDisplayProbe.o',
           OUT / 'DisplayCallTrace27.o', OUT / 'LegacyDisplaySupport23.o', gop_late,
           OUT / 'LegacyDisplayProbeStubs23.o', OUT / 'ProbeThreadWaits.o']
subprocess.run(['xcrun', 'ar', 'rcs', str(archive), *map(str, objects)], check=True)

sources = [ROOT / 'drivers/GopFramebuffer/NativeLegacyDisplay.cpp', ROOT / 'drivers/GopFramebuffer/NativeLegacyRequest.h',
           ROOT / 'drivers/GopFramebuffer/NativeExternalDisplay.h',
           ROOT / 'drivers/GopFramebuffer/NativeGOPPresenter.cpp', ROOT / 'drivers/GopFramebuffer/NativeGOPWire.h',
           ROOT / 'drivers/GopFramebuffer/NativeHalfCodes.h',
           *[ROOT / 'drivers/GopFramebuffer' / name for name in ('NativeLatchSchedule.h', 'NativeScanReturn.h', 'NativeSnapshotPin.h', 'NativeTimedPresent.h')],
           ROOT / 'drivers/GopFramebuffer/NativeGpuTrace.h',
           KITS / 'LegacyDisplayProbe.cpp', KITS / 'DisplayCallTrace27.cpp', KITS / 'UkeClassRegistration.h',
           ROOT / 'scripts' / ABI_PATH.name, Path(__file__).resolve()]
present = [p for p in sources if p.is_file()]
(OUT / 'build-report.json').write_text(json.dumps(dict(
    source_sha256={str(p.relative_to(ROOT)): sha(p) for p in present}, generated_abi_sha256=sha(OUT / 'OriginalLegacyFramebufferABI.h'),
    kernelcache_sha256=abi['kernelcache_sha256'], compiled_object_sha256=sha(obj), archive_sha256=sha(archive),
    bindings={n: hex(v) for n, v in bindings.items()}, virtual_entries=len(slots), owned_entries=owned,
    inherited_native_entries=native, original_bindings='fixed-collection-addresses', original_instructions_modified=False), indent=2) + '\n')
print(f'Built the owned Legacy backend on the iOS 26.5.2 (23F84) class: {len(owned)} owned, {len(native)} native, {len(bindings)} original bindings')