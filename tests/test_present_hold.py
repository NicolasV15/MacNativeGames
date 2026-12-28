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

    def test_probe_builds_and_passes_for_botw2_oot_botw190_and_ns1(self):
        for name, flags in (('botw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1']),
                            ('oot', ['-DGAME_OOT=1']),
                            ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1']),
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
        merge = link.index('pres_mark_dropped(first, ticket - first);')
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
        self.assertIn('unsigned paced; } pq_item;', self.mtl, 'pq_item carries the paced tick count')
        present = function_body(self.mtl, 'uint64_t mtl_present(const tex_t *t, double period, const int crop[4]) {')
        self.assertIn('*it = (pq_item){*t, period, atomic_load(&g_cur_frame), {0}, CACurrentMediaTime(), islot, 0, 0, ring, atomic_load(&g_link_paced_ticks)};', present)
        link = function_body(self.mtl, '- (void)metalDisplayLink:(CAMetalDisplayLink *)link needsUpdate:(CAMetalDisplayLinkUpdate *)update {')
        self.assertIn('ip->paced >= 2', link)
        self.assertIn('!ip->paced', link)
        self.assertIn('!it.paced', link)

    def test_own_clock_at_60_is_promotion_only(self):
        """30 a second stays on the refreshes (measured worse by our clock); enabled by default for OOT and BotW NS2 on macOS ProMotion only."""
        self.assertIn('(r == 40 && g_paced_hz == 80 && pair_own_clock_on())', function_body(self.hle, 'static int mfx_own_clock(void) {'))
        self.assertIn('(r == 60 && g_paced_hz == 120 && own_clock_on() && !nvn_even_rate_now() && mtl_display_holds_any())', function_body(self.hle, 'static int mfx_own_clock(void) {'))
        self.assertIn('#if defined(GAME_OOT) || (defined(GAME_BOTW2) && !TARGET_OS_IPHONE)\nenum { OWN_CLOCK_DEFAULT = 1 };\n#else\nenum { OWN_CLOCK_DEFAULT = 0 };\n#endif', self.hle)
        self.assertIn('nvn_policy_active(atomic_load(&g_own_clock), getenv("TOTK_OWN_CLOCK"), OWN_CLOCK_DEFAULT, getenv("TOTK_BENCH_FRAMES"))', function_body(self.hle, 'static int own_clock_on(void) {'))
        self.assertIn('s.valid && s.holds80 && nvn_display_snap_physical_hz(s) == 120', function_body(self.mtl, 'int mtl_display_holds_any(void) {'))
        front = (ROOT / 'games/totk/runtime/frontend.m').read_text()
        self.assertIn('uint64_t front_display_snapshot(void){return atomic_load_explicit(&windowDisplaySnap,memory_order_acquire);}', front)
        self.assertIn('int front_display_hz(void){return nvn_display_snap_physical_hz(nvn_display_snap_unpack(front_display_snapshot()));}', front)
        self.assertIn('atomic_store_explicit(&windowDisplaySnap,nvn_display_snap_pack(hz,physHz,holds80,variable,valid,windowDisplayGen),memory_order_release);', function_body(front, 'static void note_window_screen(void){'))
        self.assertIn('if(mtl_present_lifecycle_bump)mtl_present_lifecycle_bump();', function_body(front, 'static void front_sync_drawable(void){'))
        self.assertIn('if(mtl_present_lifecycle_bump)mtl_present_lifecycle_bump();', function_body(front, 'static void note_occlusion(const char *when){'))

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_own_clock_default_macro_per_game(self):
        """Verify OWN_CLOCK_DEFAULT: ON for GAME_BOTW2 (macOS) and GAME_OOT, OFF for botw190, totk2, totk NS1, and iOS."""
        start = self.hle.index('#if defined(GAME_OOT) || (defined(GAME_BOTW2) && !TARGET_OS_IPHONE)\nenum { OWN_CLOCK_DEFAULT = 1 };')
        snippet = self.hle[start:self.hle.index('#endif', start) + len('#endif')]
        src = (f'#include <stdio.h>\n#ifdef TEST_IOS\n#undef TARGET_OS_IPHONE\n#define TARGET_OS_IPHONE 1\n#elif !defined(TARGET_OS_IPHONE)\n#define TARGET_OS_IPHONE 0\n#endif\n'
               f'{snippet}\nint main(void) {{ printf("%d\\n", OWN_CLOCK_DEFAULT); return 0; }}\n')
        for name, flags, expected in (('botw2_mac', ['-DGAME_BOTW2=1', '-DGAME_NS2=1'], '1'),
                                      ('botw2_ios', ['-DGAME_BOTW2=1', '-DGAME_NS2=1', '-DTEST_IOS=1'], '0'),
                                      ('oot', ['-DGAME_OOT=1'], '1'),
                                      ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1'], '0'),
                                      ('totk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1'], '0'),
                                      ('totk_ns1', [], '0')):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                cfile, exe = Path(tmp) / 'check.c', Path(tmp) / 'check'
                cfile.write_text(src)
                subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', *flags, str(cfile), '-o', str(exe)], check=True)
                out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.strip()
                self.assertEqual(out, expected)

    def test_switches(self):
        self.assertIn('getenv("DM_PRESENT_HOLD")', self.mtl)
        flags = function_body(self.mtl, 'static int present_hold_flag(const char *name, int v) {')
        for name in ('present_hold', 'present_late_n', 'present_late_us', 'present_late_copy_us'):
            self.assertIn(f'!strcmp(name,"{name}")', flags)
        self.assertIn('if (present_hold_flag(name, v)) return;', function_body(self.mtl, 'void dm_gfx_set_flag(const char *name, int v) {'))
        self.assertRegex(self.mtl, re.escape('static _Atomic int g_present_late_n = -1, g_late_handover_us, g_late_copy_us;'), 'the late-frame diagnostic is off by default')


if __name__ == '__main__':
    unittest.main()
