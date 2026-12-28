"""The display link holds a picture for its whole-refresh period (#2389, nvn_present_hold.h).

Ocarina of Time at the 40 fps lock on a 120 Hz display showed 33 + 17 ms pairs: with the display link (DM_PRESENT_LINK=1,
the default) a frame handed over just after a tick went up a refresh late and the next one on its own tick, while
DM_PRESENT_LINK=0 (presentAfterMinimumDuration) gave a steady 25 ms. The link's drawables refuse
presentAfterMinimumDuration (probe 2026-12-02: "should not be called when using CAMetalDisplayLink"), so the link
callback holds the picture itself. tests/present_hold_probe.c runs nvn_present_hold.h on simulated tick timelines; with
--old (no hold) the same checks must fail."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NVN = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn'
MTL = NVN / 'nvn_mtl.m'
HLE = NVN / 'hle_nvn.c'


def function_body(src, signature):
    start = src.index(signature)
    depth, i = 0, src.index('{', start + len(signature) - 1)
    for j in range(i, len(src)):
        depth += {'{': 1, '}': -1}.get(src[j], 0)
        if depth == 0:
            return src[start:j + 1]
    raise AssertionError(signature)


@unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
class HoldSimulation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.probe = Path(self.tmp.name) / 'probe'
        build = subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', f'-I{NVN}',
                                str(ROOT / 'tests/present_hold_probe.c'), '-o', str(self.probe)], capture_output=True, text=True)
        if build.returncode:
            self.skipTest(f'clang could not build the probe: {build.stderr[-300:]}')

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_picture_stays_up_its_whole_refresh_period(self):
        run = subprocess.run([str(self.probe)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)['status'], 'pass', run.stderr)

    def test_probe_builds_and_passes_for_totk2_oot_and_ns1(self):
        for name, flags in (('totk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1']),
                            ('oot', ['-DGAME_OOT=1']),
                            ('totk_ns1', [])):
            with self.subTest(name):
                exe = Path(self.tmp.name) / f'probe_{name}'
                subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', f'-I{NVN}',
                                *flags, str(ROOT / 'tests/present_hold_probe.c'), '-o', str(exe)], check=True)
                run = subprocess.run([str(exe)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(json.loads(run.stdout)['status'], 'pass', run.stderr)

    def test_the_old_callback_fails_the_same_checks(self):
        run = subprocess.run([str(self.probe), '--old'], capture_output=True, text=True)
        result = json.loads(run.stdout)
        self.assertEqual(result['status'], 'fail', run.stderr)
        self.assertGreaterEqual(result['failures'], 7, run.stderr)
        self.assertRegex(run.stderr, r'lock 40 @120 jitter lat 2: 33\+17 pairs [1-9]', 'the reported 33 + 17 pairs')


class HoldWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mtl = MTL.read_text()
        cls.hle = HLE.read_text()

    def test_one_rounding_for_both_paths(self):
        body = function_body(self.mtl, 'static double present_min_duration(double period) {')
        self.assertIn('return nvn_present_min_duration(period, tick);', body)
        self.assertNotIn('floor(', body, 'the rounding lives in nvn_present_hold.h only')

    def test_the_link_callback_holds_the_first_picture_of_a_game_frame(self):
        link = function_body(self.mtl, '- (void)metalDisplayLink:(CAMetalDisplayLink *)link needsUpdate:(CAMetalDisplayLinkUpdate *)update {')
        mac = link.index('#if !TARGET_OS_IPHONE')
        skip = link.index('nvn_hold_skip(&g_hold, tts, ip->period, tick,')
        taken = link.index('g_pq_read = interp >= 0 ? ticket - 1 : ticket;')
        merge = link.index('g_link_dropped += ticket - first;')
        self.assertLess(mac, skip)
        self.assertLess(skip, taken, 'a held tick leaves the frame in the queue')
        self.assertLess(skip, merge, 'a held tick merges nothing away')
        self.assertIn('ip->paced >= 2', link[mac:skip])
        self.assertIn('hold_on()', link[mac:skip])
        self.assertIn('nvn_interp_game_due(ip->interp_ts, ip->period, tick, tts)', link, 'the interpolation rule is the tested one')

    def test_only_frames_the_display_link_paced(self):
        acquire = self.hle[self.hle.index('NVN(nvnWindowAcquireTexture'):]
        acquire = acquire[:acquire.index('\nNVN(')]
        self.assertIn('int link_paced = mtl_link_active() && !uncapped_now() && !mfx_own_clock();', acquire)
        self.assertIn('mtl_link_paced_ticks(link_paced ? present_ticks(o) : 0);', acquire)
        self.assertIn('if (link_paced) { if (mtl_link_wait_tick(', acquire, 'the same condition paces the frame')
        self.assertIn('atomic_load(&g_link_paced_ticks)}', function_body(self.mtl, 'uint64_t mtl_present(const tex_t *t, double period, const int crop[4]) {'))

    def test_own_clock_at_60_is_promotion_only(self):
        """30 a second stays on the refreshes (measured worse by our clock); enabled by default for OOT and TOTK NS2 on ProMotion only."""
        self.assertIn('(r == 60 && g_paced_hz == 120 && own_clock_on() && !nvn_even_rate_now() && !mtl_vr_active() && mtl_display_holds_any())', function_body(self.hle, 'static int mfx_own_clock(void) {'))
        self.assertIn('#if defined(GAME_OOT) || defined(GAME_TOTK2)\nenum { OWN_CLOCK_DEFAULT = 1 };\n#else\nenum { OWN_CLOCK_DEFAULT = 0 };\n#endif', self.hle)
        self.assertIn('OWN_CLOCK_DEFAULT && !getenv("TOTK_BENCH_FRAMES")', function_body(self.hle, 'static int own_clock_on(void) {'))
        holds_any = function_body(self.mtl, 'int mtl_display_holds_any(void) {')
        self.assertIn('uint32_t caps = front_display_caps();', holds_any, 'readers consume packed atomic display caps')
        self.assertIn('front_display_holds_80() && mtl_display_hz() == 120', holds_any)
        for game in ('totk', 'oot'):
            with self.subTest(frontend=game):
                front = (ROOT / f'games/{game}/runtime/frontend.m').read_text()
                self.assertIn('static _Atomic uint32_t windowDisplayCaps;', front)
                self.assertIn('uint32_t front_display_caps(void){return atomic_load_explicit(&windowDisplayCaps,memory_order_acquire);}', front)
                self.assertIn('int front_display_hz(void){return (int)(front_display_caps()&FRONT_DISP_HZ_MASK);}', front)
                self.assertIn('int front_display_holds_80(void){return (front_display_caps()&FRONT_DISP_HOLDS_80)!=0;}', front)
                self.assertIn('int front_display_variable(void){return (front_display_caps()&FRONT_DISP_VARIABLE)!=0;}', front)
                note = function_body(front, 'static void note_window_screen(void){')
                self.assertIn('if(screen_holds_80(scr))caps|=FRONT_DISP_HOLDS_80;', note)
                self.assertIn('if(scr&&scr.maximumRefreshInterval>scr.minimumRefreshInterval+1e-5)caps|=FRONT_DISP_VARIABLE;', note)
                self.assertIn('atomic_exchange_explicit(&windowDisplayCaps,caps,memory_order_acq_rel);', note)

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_cross_screen_atomic_caps_no_tearing(self):
        """Regression (#4): flipping between ProMotion 120 Hz and fixed 60 Hz via one _Atomic uint32_t never exposes torn state."""
        probe_src = r'''
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
enum { FRONT_DISP_HZ_MASK = 0xffffu, FRONT_DISP_HOLDS_80 = 1u << 16, FRONT_DISP_VARIABLE = 1u << 17 };
static _Atomic uint32_t g_caps;
static _Atomic int g_done;
static void *writer(void *arg) {
    (void)arg;
    const uint32_t promo = 120u | FRONT_DISP_HOLDS_80 | FRONT_DISP_VARIABLE;
    const uint32_t fixed60 = 60u;
    for (int i = 0; i < 200000; i++)
        atomic_exchange_explicit(&g_caps, (i & 1) ? promo : fixed60, memory_order_acq_rel);
    atomic_store_explicit(&g_done, 1, memory_order_release);
    return NULL;
}
int main(void) {
    atomic_store_explicit(&g_caps, 60u, memory_order_release);
    pthread_t th;
    if (pthread_create(&th, NULL, writer, NULL)) return 2;
    uint64_t torn = 0, reads = 0;
    while (!atomic_load_explicit(&g_done, memory_order_acquire)) {
        uint32_t c = atomic_load_explicit(&g_caps, memory_order_acquire);
        int hz = (int)(c & FRONT_DISP_HZ_MASK);
        int h80 = (c & FRONT_DISP_HOLDS_80) != 0;
        int var = (c & FRONT_DISP_VARIABLE) != 0;
        if (!((hz == 120 && h80 == 1 && var == 1) || (hz == 60 && h80 == 0 && var == 0))) torn++;
        reads++;
    }
    pthread_join(th, NULL);
    printf("reads=%llu torn=%llu\n", (unsigned long long)reads, (unsigned long long)torn);
    return torn != 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / 'caps.c', Path(tmp) / 'caps'
            src.write_text(probe_src)
            subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pthread', str(src), '-o', str(exe)], check=True)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=20)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('torn=0', run.stdout)

    def test_switches(self):
        self.assertIn('getenv("DM_PRESENT_HOLD")', self.mtl)
        flags = function_body(self.mtl, 'static int present_hold_flag(const char *name, int v) {')
        for name in ('present_hold', 'present_late_n', 'present_late_us', 'present_late_copy_us'):
            self.assertIn(f'!strcmp(name,"{name}")', flags)
        self.assertIn('if (present_hold_flag(name, v)) return;', function_body(self.mtl, 'void dm_gfx_set_flag(const char *name, int v) {'))
        self.assertRegex(self.mtl, re.escape('static _Atomic int g_present_late_n = -1, g_late_handover_us, g_late_copy_us;'), 'the late-frame diagnostic is off by default')


if __name__ == '__main__':
    unittest.main()
