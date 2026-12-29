"""NS1 Zelda (TARGET_OS_IPHONE && GAME_TOTK_RT) 4-6 GB memory & thermal guard tests.

Verifies all five deliverables and cross-platform invariants:
  1. shared/third_party/d2r_gfx/gfx/nvn/totk_pipeline_archive.h:
     - Adaptive iOS GAME_TOTK_RT open-archive LRU cap (<6 GiB -> 128, >=6 GiB -> 256,
       TOTK_PAR_OPEN_MAX still overrides; macOS stays 256).
     - par_evict_pressure() trim helper (LRU eviction, releases outside g_par_mu, idempotent).
  2. games/totk/third_party/d2r_gfx/gfx/nvn/nvn_mtl.m:
     - Preserves full mip chains on iOS for NS1 (mip_drop_of #elif TARGET_OS_IPHONE returns 0, no return 1).
     - Tunes res_over_working_set() (90% -> 82% on <6 GiB GAME_TOTK_RT) and pkg_evict_sweep()
       (low/high/crit thresholds, tighter residency idle age, invokes par_evict_pressure() when over).
     - Keeps macOS behavior 100% untouched.
  3. games/totk/third_party/d2r_gfx/gfx/nvn/hle_nvn.c:
     - Wires dm_thermal_now() into TOTK_THERMAL_GUARD (default 1 on iOS, 0 on macOS, 0 disables).
     - State-transition logging and hysteresis frame-rate ceiling (Serious -> 40 on 120 Hz / 30 on 60 Hz,
       Critical -> 30, recover only after >=5s continuously at <=Fair) without overriding a lower user cap.
  4. games/totk/runtime/services.c:
     - Weak dm_thermal_now() included in mc_report() [mem-classes] telemetry line.
  5. Compiled C/ObjC behavioral probes executing the exact extracted production functions.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ROOT / 'games/totk/runtime/services.c'
NVN = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn'
SHARED_NVN = ROOT / 'shared/third_party/d2r_gfx/gfx/nvn'


def function_def(source: str, sig: str) -> str:
    """Return full function definition starting at sig through its matching closing brace."""
    pos = 0
    while True:
        idx = source.index(sig, pos)
        eol = source.index('\n', idx)
        if '{' in source[idx:eol]:
            break
        pos = eol + 1
    start = source.index('{', idx)
    depth = 0
    for i in range(start, len(source)):
        ch = source[i]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return source[idx:i + 1]
    raise AssertionError(f'unclosed function {sig}')


def function_body(source: str, sig: str) -> str:
    defn = function_def(source, sig)
    return defn[defn.index('{'):]


class IosNs1MemThermalSourceTests(unittest.TestCase):
    services = SERVICES.read_text()
    nvn_mtl = (NVN / 'nvn_mtl.m').read_text()
    hle_nvn = (NVN / 'hle_nvn.c').read_text()
    par = (SHARED_NVN / 'totk_pipeline_archive.h').read_text()

    def test_pipeline_archive_adaptive_cap_and_pressure_trim(self):
        cap_ws = function_def(self.par, 'static NSUInteger par_open_cap_for_ws(uint64_t ws, const char *e) {')
        self.assertIn('#if TARGET_OS_IPHONE && defined(GAME_TOTK_RT)', cap_ws)
        self.assertIn('6ull << 30', cap_ws)
        self.assertIn('? 128 : 256', cap_ws)
        self.assertIn('const long dflt = 256;', cap_ws)

        cap_fn = function_def(self.par, 'static NSUInteger par_open_cap(void) {')
        self.assertIn('recommendedMaxWorkingSetSize', cap_fn)
        self.assertIn('getenv("TOTK_PAR_OPEN_MAX")', cap_fn)

        note = function_body(self.par, 'static void par_open_note(NSString *name) {')
        self.assertIn('par_open_cap()', note)

        trim = function_def(self.par, '__attribute__((unused)) static NSUInteger par_evict_pressure(void) {')
        self.assertIn('pthread_mutex_lock(&g_par_mu);', trim)
        self.assertIn('pthread_mutex_unlock(&g_par_mu);', trim)
        self.assertIn('[g_par_open removeObjectForKey:old];', trim)
        # Releases MTLBinaryArchive references outside g_par_mu
        self.assertGreater(trim.rindex('dropped = nil;'), trim.rindex('pthread_mutex_unlock(&g_par_mu);'))
        # Non-LRU builds keep a clean no-op stub
        self.assertIn('__attribute__((unused)) static NSUInteger par_evict_pressure(void) { return 0; }', self.par)

    def test_nvn_mtl_preserves_full_mips_and_tunes_low_working_set(self):
        # Preserve full mip chains on iOS for NS1 Zelda
        mip = function_body(self.nvn_mtl, 'static unsigned mip_drop_of(const tex_t *t) {')
        ios_other = mip[mip.index('#elif TARGET_OS_IPHONE'):mip.index('#elif defined(GAME_OOT)')]
        self.assertIn('return 0;', ios_other)
        self.assertNotIn('return 1', ios_other)

        # res_over_working_set tunes <6 GiB GAME_TOTK_RT while preserving OOT/macOS invariants
        res = function_body(self.nvn_mtl, 'static uint64_t res_over_working_set(void) {')
        ios_res, mac_res = res.split('#else', 1)
        self.assertIn('strtoull(e, NULL, 10) : 95;', ios_res)
        self.assertIn('#if defined(GAME_TOTK_RT)', ios_res)
        self.assertIn('ws < (6ull << 30)', ios_res)
        self.assertIn('pct = 90; gap = 8;', ios_res)
        self.assertIn('return 0;', mac_res)

        # pkg_evict_sweep tunes <6 GiB thresholds & idle ages and trims open archives when over working set
        sweep = function_body(self.nvn_mtl, 'static void pkg_evict_sweep(void) {')
        self.assertIn('if (over) par_evict_pressure();', sweep)
        self.assertIn('ios_low_working_set()', sweep)
        self.assertIn('low_ws ? 280 : 250', sweep)
        self.assertIn('low_ws ? 400 : 350', sweep)
        self.assertIn('low_ws ? 180 : 150', sweep)
        # par_evict_pressure is invoked before taking registry_lock / g_smu
        self.assertLess(sweep.index('par_evict_pressure()'), sweep.index('registry_lock();'))

    def test_hle_nvn_thermal_guard_wiring_and_mac_default_off(self):
        en = function_body(self.hle_nvn, 'static int thermal_guard_enabled(void) {')
        self.assertIn('getenv("TOTK_THERMAL_GUARD")', en)
        ios_en, mac_en = en.split('#else', 1)
        self.assertIn('#if TARGET_OS_IPHONE', ios_en)
        self.assertIn('!(e && !strcmp(e, "0"))', ios_en)
        self.assertIn('strcmp(e, "0") != 0', mac_en)

        tick = function_body(self.hle_nvn, 'static void thermal_guard_tick(uint64_t now) {')
        self.assertIn('dm_thermal_now()', tick)
        self.assertIn('THERMAL_SAMPLE_NS', tick)
        self.assertIn('pthread_mutex_lock(&g_thermal_mu);', tick)
        self.assertIn('uint64_t cur = now_ns();', tick)
        self.assertIn('cur < prev_sample || cur - prev_sample < THERMAL_SAMPLE_NS', tick)
        self.assertIn('pthread_mutex_unlock(&g_thermal_mu);', tick)
        self.assertIn('[thermal] state', tick)
        self.assertIn('[thermal] recovered', tick)

        hold = function_body(self.hle_nvn, 'static int game_hold_fps(void) {')
        self.assertIn('apply_thermal_ceiling(rate, g_hz, atomic_load(&g_thermal_cap))', hold)
        # Does not mutate user's g_fps_lock
        self.assertNotIn('g_fps_lock', hold)

        acq = function_body(self.hle_nvn, 'NVN(nvnWindowAcquireTexture, NVNwindowAcquireTextureResult,')
        self.assertIn('thermal_guard_tick(', acq)
        pres = function_body(self.hle_nvn, 'NVN(nvnQueuePresentTexture, void,')
        self.assertIn('thermal_guard_tick(', pres)

    def test_services_mc_report_includes_weak_thermal(self):
        self.assertIn('__attribute__((weak)) int dm_thermal_now(void);', self.services)
        mc = function_body(self.services, 'static void mc_report(const char *why, long long left) {')
        self.assertIn('dm_thermal_now?dm_thermal_now():-1', mc)
        self.assertIn('| thermal %d', mc)


class IosNs1MemThermalBehaviorTests(unittest.TestCase):
    hle_nvn = (NVN / 'hle_nvn.c').read_text()
    par = (SHARED_NVN / 'totk_pipeline_archive.h').read_text()

    def test_thermal_guard_hysteresis_and_cap_precedence_probe(self):
        """Compile and run the exact extracted thermal guard state machine from hle_nvn.c."""
        enum_idx = self.hle_nvn.index('enum { THERMAL_NOMINAL = 0,')
        end_idx = self.hle_nvn.index('static thermal_guard_state g_thermal_guard')
        snippet = self.hle_nvn[enum_idx:end_idx]

        # Strip thermal_guard_enabled (uses LOG) since we test the pure state machine & cap precedence directly
        en_start = snippet.index('static int thermal_guard_enabled(void) {')
        en_end = snippet.index('static int thermal_guard_ceiling_for(')
        pure_snippet = snippet[:en_start] + snippet[en_end:]

        probe = f'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

{pure_snippet}

static const uint64_t SEC = 1000000000ull;

int main(void) {{
    int rec = 0;

    /* 1. Nominal / Fair -> no ceiling */
    thermal_guard_state s = {{-1, 0, 0, 0}};
    assert(thermal_guard_step(&s, THERMAL_NOMINAL, 0, 120, &rec) == 0 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 1 * SEC, 120, &rec) == 0 && !rec);

    /* 2. Serious -> 40 fps on 120 Hz, 30 fps on 60 Hz (and unknown 0 Hz) */
    assert(thermal_guard_step(&s, THERMAL_SERIOUS, 2 * SEC, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&s, THERMAL_SERIOUS, 3 * SEC, 60, &rec) == 30 && !rec);
    assert(thermal_guard_step(&s, THERMAL_SERIOUS, 3 * SEC, 0, &rec) == 30 && !rec);

    /* 3. Recovery hysteresis: requires >=5s continuous at <=Fair */
    assert(thermal_guard_step(&s, THERMAL_FAIR, 10 * SEC, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&s, THERMAL_NOMINAL, 14 * SEC + 999999999ull, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&s, THERMAL_NOMINAL, 15 * SEC, 120, &rec) == 0 && rec == 1);

    /* 4. Bounce back to Serious resets the 5s recovery timer */
    assert(thermal_guard_step(&s, THERMAL_SERIOUS, 20 * SEC, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 21 * SEC, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 25 * SEC, 120, &rec) == 40 && !rec); /* only 4s */
    assert(thermal_guard_step(&s, THERMAL_SERIOUS, 25 * SEC + 1, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 26 * SEC, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 30 * SEC, 120, &rec) == 40 && !rec); /* only 4s since reset */
    assert(thermal_guard_step(&s, THERMAL_FAIR, 31 * SEC, 120, &rec) == 0 && rec == 1);

    /* 5. Critical -> 30 fps on both 120 Hz and 60 Hz; dropping to Serious does NOT relax before <=Fair >=5s */
    assert(thermal_guard_step(&s, THERMAL_CRITICAL, 40 * SEC, 120, &rec) == 30 && !rec);
    assert(thermal_guard_step(&s, THERMAL_CRITICAL, 41 * SEC, 60, &rec) == 30 && !rec);
    assert(thermal_guard_step(&s, THERMAL_SERIOUS, 42 * SEC, 120, &rec) == 30 && !rec);
    assert(thermal_guard_step(&s, THERMAL_SERIOUS, 50 * SEC, 120, &rec) == 30 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 51 * SEC, 120, &rec) == 30 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 55 * SEC + 999999999ull, 120, &rec) == 30 && !rec);
    assert(thermal_guard_step(&s, THERMAL_FAIR, 56 * SEC, 120, &rec) == 0 && rec == 1);

    /* 6. Edge case: cooling starting at timestamp 0 */
    thermal_guard_state z = {{-1, 0, 0, 0}};
    assert(thermal_guard_step(&z, THERMAL_SERIOUS, 0, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&z, THERMAL_FAIR, 0, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&z, THERMAL_FAIR, 4 * SEC, 120, &rec) == 40 && !rec);
    assert(thermal_guard_step(&z, THERMAL_FAIR, 5 * SEC, 120, &rec) == 0 && rec == 1);

    /* 7. Negative state (-1 on Mac / unsupported) leaves inactive state untouched */
    thermal_guard_state m = {{-1, 0, 0, 0}};
    assert(thermal_guard_step(&m, -1, 100 * SEC, 120, &rec) == 0 && !rec);

    /* 8. User cap & clock ceiling precedence: never overrides a lower user cap or lower g_hz */
    assert(apply_thermal_ceiling(0, 120, 0) == 0);
    assert(apply_thermal_ceiling(0, 120, 40) == 40);
    assert(apply_thermal_ceiling(0, 120, 30) == 30);
    assert(apply_thermal_ceiling(0, 30, 40) == 0);   /* TOTK_UNCAPPED_HZ=30 must not be raised to 40 */
    assert(apply_thermal_ceiling(0, 40, 40) == 0);
    assert(apply_thermal_ceiling(0, 40, 30) == 30);
    assert(apply_thermal_ceiling(0, 0, 40) == 40);
    assert(apply_thermal_ceiling(60, 120, 40) == 40);
    assert(apply_thermal_ceiling(120, 120, 40) == 40);
    assert(apply_thermal_ceiling(60, 120, 30) == 30);
    assert(apply_thermal_ceiling(40, 120, 30) == 30);
    assert(apply_thermal_ceiling(30, 120, 40) == 30);
    assert(apply_thermal_ceiling(30, 120, 30) == 30);
    assert(apply_thermal_ceiling(24, 120, 30) == 24);
    assert(apply_thermal_ceiling(30, 120, 0) == 30);

    /* 8b. Display tick conversion under thermal-only hold: never speeds up a slower non-held interval */
    assert(thermal_effective_ticks(2, 40, 60, 30, 0) == 3);   /* 60Hz screen, 40Hz clock, interval=2 (20fps) -> 3 ticks, not 2 (30fps) */
    assert(thermal_effective_ticks(2, 60, 120, 40, 0) == 4);  /* 120Hz screen, 60Hz clock, interval=2 (30fps) -> 4 ticks, not 3 (40fps) */
    assert(thermal_effective_ticks(1, 120, 120, 40, 0) == 3); /* 120Hz screen, 120Hz clock, interval=1 -> 3 ticks (40fps) */
    assert(thermal_effective_ticks(2, 40, 60, 30, 30) == 2);  /* explicit base_hold keeps standard 2 ticks */

    /* 9. State names */
    assert(strcmp(thermal_state_name(0), "nominal") == 0);
    assert(strcmp(thermal_state_name(1), "fair") == 0);
    assert(strcmp(thermal_state_name(2), "serious") == 0);
    assert(strcmp(thermal_state_name(3), "critical") == 0);

    printf("PASS\\n");
    return 0;
}}
'''
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'probe.c'
            exe = Path(tmp) / 'probe'
            src.write_text(probe)
            built = subprocess.run(
                ['xcrun', 'clang', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(built.returncode, 0, built.stderr)
            res = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), 'PASS')

    def test_pipeline_archive_cap_and_pressure_trim_probe(self):
        """Compile and run the exact extracted par_open_cap_for_ws / par_open_note / par_evict_pressure."""
        cap_ws = function_def(self.par, 'static NSUInteger par_open_cap_for_ws(uint64_t ws, const char *e) {')
        cap_fn = function_def(self.par, 'static NSUInteger par_open_cap(void) {')
        note_fn = function_def(self.par, 'static void par_open_note(NSString *name) {')
        trim_fn = function_def(self.par, '__attribute__((unused)) static NSUInteger par_evict_pressure(void) {')

        probe = f'''
#import <Foundation/Foundation.h>
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

@protocol MTLBinaryArchive <NSObject>
@end
@interface FakeArchive : NSObject <MTLBinaryArchive>
@end
@implementation FakeArchive
@end
@interface FakeDevice : NSObject
@property (nonatomic) uint64_t recommendedMaxWorkingSetSize;
@end
@implementation FakeDevice
@end

static FakeDevice *g_dev;
static pthread_mutex_t g_par_mu = PTHREAD_MUTEX_INITIALIZER;
static NSMutableDictionary<NSString *, id<MTLBinaryArchive>> *g_par_open;
static NSMutableArray<NSString *> *g_par_open_lru;
static uint64_t g_par_open_closed;
static int g_par_on = 1;
static void mlog_sink(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void mlog_sink(const char *fmt, ...) {{ (void)fmt; }}
#define MLOG(...) mlog_sink(__VA_ARGS__)

#undef TARGET_OS_IPHONE
#define TARGET_OS_IPHONE 1
#define GAME_TOTK_RT 1

{cap_ws}
{cap_fn}
{note_fn}
{trim_fn}

int main(void) {{
    @autoreleasepool {{
        /* 1. Adaptive cap by Metal recommendedMaxWorkingSetSize */
        assert(par_open_cap_for_ws(4ull << 30, NULL) == 128);
        assert(par_open_cap_for_ws((6ull << 30) - 1, NULL) == 128);
        assert(par_open_cap_for_ws(6ull << 30, NULL) == 256);
        assert(par_open_cap_for_ws(8ull << 30, NULL) == 256);
        assert(par_open_cap_for_ws(0, NULL) == 256);

        /* 2. TOTK_PAR_OPEN_MAX overrides */
        assert(par_open_cap_for_ws(4ull << 30, "64") == 64);
        assert(par_open_cap_for_ws(4ull << 30, "512") == 512);
        assert(par_open_cap_for_ws(4ull << 30, "0") == NSUIntegerMax);
        assert(par_open_cap_for_ws(4ull << 30, "3") == 8);

        /* 3. Live LRU cap = 128 on a 4 GiB device + par_evict_pressure() trim to 32 */
        unsetenv("TOTK_PAR_OPEN_MAX");
        g_dev = [FakeDevice new];
        g_dev.recommendedMaxWorkingSetSize = 4ull << 30;
        g_par_open = [NSMutableDictionary dictionary];

        pthread_mutex_lock(&g_par_mu);
        for (int i = 0; i < 140; i++) {{
            NSString *k = [NSString stringWithFormat:@"k%d", i];
            g_par_open[k] = [FakeArchive new];
            par_open_note(k);
        }}
        assert(g_par_open.count == 128);
        assert(g_par_open_lru.count == 128);
        assert(g_par_open[@"k0"] == nil);
        assert(g_par_open[@"k11"] == nil);
        assert(g_par_open[@"k12"] != nil);
        assert(g_par_open[@"k139"] != nil);
        pthread_mutex_unlock(&g_par_mu);

        /* Pressure trim drops 96 oldest (k12..k107), keeps 32 newest (k108..k139) */
        NSUInteger dropped = par_evict_pressure();
        assert(dropped == 96);
        assert(g_par_open.count == 32);
        assert(g_par_open_lru.count == 32);
        assert(g_par_open[@"k107"] == nil);
        assert(g_par_open[@"k108"] != nil);
        assert(g_par_open[@"k139"] != nil);

        /* Second immediate call is an idempotent no-op */
        assert(par_evict_pressure() == 0);
        assert(g_par_open.count == 32);

        printf("PASS\\n");
    }}
    return 0;
}}
'''
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'par_probe.m'
            exe = Path(tmp) / 'par_probe'
            src.write_text(probe)
            built = subprocess.run(
                ['xcrun', 'clang', '-fobjc-arc', '-O1', '-Wall', '-Wextra', '-Werror',
                 '-framework', 'Foundation', str(src), '-o', str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(built.returncode, 0, built.stderr)
            res = subprocess.run([str(exe)], capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), 'PASS')


if __name__ == '__main__':
    unittest.main()
