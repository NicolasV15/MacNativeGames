"""A locked 60 on a display that can vary its refresh shows each picture at every refresh, and its delay does not add up."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NVN = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn'


class PresentRepeat(unittest.TestCase):
    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_simulated_displays(self):
        for name, flags in (('botw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1']),
                            ('oot', ['-DGAME_OOT=1']),
                            ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1']),
                            ('totk_ns1', [])):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                exe = Path(tmp) / f'probe_{name}'
                subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pthread', '-I', str(NVN),
                                *flags, str(ROOT / 'tests/present_repeat_probe.c'), '-lm', '-o', str(exe)], check=True)
                run = subprocess.run([str(exe)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stdout)
                self.assertNotIn('FAIL', run.stdout)

    def test_wiring(self):
        mtl = (NVN / 'nvn_mtl.m').read_text()
        fits = mtl[mtl.index('static int repeat_fits_snap(double period, const nvn_display_snap *s) {'):mtl.index('static void present_again(')]
        self.assertIn('!s || !s->valid || !present_repeat_on() || mfx_enabled() || hdr_on() || nogpu() || !g_blit_pso', fits)
        self.assertIn('nvn_repeat_ticks(mtl_link_hz_for_snap(*s), s->variable, period)', fits)
        again = mtl[mtl.index('static void present_again('):mtl.index('@implementation NvMetalDisplayLinkDelegate')]
        self.assertIn('nvn_repeat_can_use(&g_repeat, g_pring_tk, PRING_N', again)
        self.assertLess(again.index('g_pring_busy[ring]++; g_present_alloc_busy[alloc_i] = 1; g_pq_inflight++;'),
                        again.index('pthread_mutex_unlock(&g_pq_mu);\n    if (!dr || !dr.texture)'),
                        'in-flight repeat encoding is accounted under g_pq_mu before unlocking')
        self.assertIn('(void)src; (void)keep_up;', again, 'GPU-in-use textures are retained until feedback completes')
        link_start = mtl.index('- (void)metalDisplayLink:(CAMetalDisplayLink *)link needsUpdate:')
        link = mtl[link_start:mtl.index('@end', link_start)]
        self.assertIn('int link_hz = mtl_link_hz_for_snap(dsnap);', link, 'callback uses unified link_hz helper')
        self.assertLess(link.index('uint64_t gen0 = atomic_load_explicit(&g_repeat_gen, memory_order_acquire);\n    g_pq_inflight++;'),
                        link.index('pthread_cond_broadcast(&g_pq_cv);\n    pthread_mutex_unlock(&g_pq_mu);\n    int submitted;'),
                        'normal submit captures gen0 and accounts inflight inside dequeue lock')
        self.assertIn('g_pq_inflight--;   // release the encoding reference symmetrically on every path (submit, skip, or error)\n    pthread_cond_broadcast(&g_pq_cv);', link)
        self.assertIn('nvn_resolve_link_hz(s, even, pair_on, mfx_enabled() == MFX_40)', mtl)
        self.assertIn('nvn_repeat_claim_slot(&g_repeat, g_pring_tk, g_pring_busy, PRING_N, g_pq_read, present_repeat_on())', mtl)
        self.assertIn('nvn_repeat_publish(&g_repeat, submitted, interp, ring, PRING_N, g_pring_tk', mtl)
        self.assertIn('nvn_outup_key_match(&last_key, &cur)', mtl)
        self.assertIn('static _Atomic uint64_t g_link_tick_ns;', mtl)
        self.assertIn('static pthread_mutex_t g_pres_mu = PTHREAD_MUTEX_INITIALIZER;', mtl)
        self.assertIn('nvn_policy_active(atomic_load(&g_present_repeat), getenv("TOTK_PRESENT_REPEAT"), PRESENT_REPEAT_DEFAULT, getenv("TOTK_BENCH_FRAMES"))', mtl)
        self.assertIn('#if defined(GAME_OOT) || (defined(GAME_BOTW2) && !TARGET_OS_IPHONE)\nenum { PRESENT_REPEAT_DEFAULT = 1 };\n#else\nenum { PRESENT_REPEAT_DEFAULT = 0 };\n#endif', mtl)
        link_helper = mtl[mtl.index('static int mtl_link_hz_for_snap(nvn_display_snap s) {'):mtl.index('int mtl_link_hz(void) {')]
        self.assertIn('#if defined(GAME_OOT) || defined(GAME_BOTW2)\n    int pair_on = pair_link_on();\n#else\n    int pair_on = 0;\n#endif',
                      link_helper, 'Switch 1 totk/botw and totk2 40+40 link rate stay untouched on bw2 branch and isolated under TOTK_BENCH_FRAMES')

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_bench_frames_policy_matrix(self):
        """Verify TOTK_BENCH_FRAMES disables all new pacing policies and runtime overrides unless explicitly opted in via env."""
        src = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nvn_present_repeat.h"
static int pair_link(const char *pair_env, const char *oc_env, const char *bench_env) {
    if (pair_env && *pair_env) return nvn_policy_active(-1, pair_env, 1, bench_env);
    return nvn_policy_active(-1, oc_env, 1, bench_env);
}
int main(void) {
    /* 1. Empty string TOTK_BENCH_FRAMES="" is NOT a benchmark: defaults and runtime flags work normally */
    assert(nvn_policy_active(-1, NULL, 1, "") == 1);
    assert(nvn_policy_active(1, NULL, 0, "") == 1);
    assert(nvn_policy_active(0, NULL, 1, "") == 0);
    assert(pair_link(NULL, NULL, "") == 1);
    /* 2. Active TOTK_BENCH_FRAMES="/tmp/b.txt": locked-60 own-clock, 60+60 own-clock, repeat, even-rate, 40+40 pair,
          AND runtime flag overrides (runtime_flag=1) are ALL OFF without explicit env opt-in */
    assert(nvn_policy_active(-1, NULL, 1, "/tmp/b.txt") == 0);
    assert(nvn_policy_active(1, NULL, 1, "/tmp/b.txt") == 0);
    assert(nvn_policy_active(1, "0", 1, "/tmp/b.txt") == 0);
    assert(pair_link(NULL, NULL, "/tmp/b.txt") == 0);
    /* 3. Explicit env opt-in wins even when TOTK_BENCH_FRAMES is active; runtime flag=0 can still turn it off */
    assert(nvn_policy_active(-1, "1", 1, "/tmp/b.txt") == 1);
    assert(nvn_policy_active(1, "1", 0, "/tmp/b.txt") == 1);
    assert(nvn_policy_active(0, "1", 1, "/tmp/b.txt") == 0);
    assert(pair_link("1", NULL, "/tmp/b.txt") == 1);
    assert(pair_link(NULL, "1", "/tmp/b.txt") == 1);
    /* 4. Explicit disable wins when TOTK_BENCH_FRAMES is unset or empty */
    assert(nvn_policy_active(-1, "0", 1, NULL) == 0);
    assert(pair_link("0", "1", NULL) == 0);
    puts("bench_matrix_ok");
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            cfile, exe = Path(tmp) / 'bench.c', Path(tmp) / 'bench'
            cfile.write_text(src)
            subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(NVN), str(cfile), '-o', str(exe)], check=True)
            out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, 'bench_matrix_ok')

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_default_policy_macros_per_game(self):
        """Verify preprocessor defaults: ON for GAME_BOTW2 (macOS) and GAME_OOT, OFF for botw190, totk2, totk NS1, and iOS."""
        mtl = (NVN / 'nvn_mtl.m').read_text()
        start = mtl.index('#if defined(GAME_OOT) || (defined(GAME_BOTW2) && !TARGET_OS_IPHONE)\nenum { PRESENT_REPEAT_DEFAULT = 1 };')
        snippet = mtl[start:mtl.index('#endif', start) + len('#endif')]
        src = (f'#include <stdio.h>\n#ifdef TEST_IOS\n#undef TARGET_OS_IPHONE\n#define TARGET_OS_IPHONE 1\n#elif !defined(TARGET_OS_IPHONE)\n#define TARGET_OS_IPHONE 0\n#endif\n'
               f'{snippet}\nint main(void) {{ printf("%d\\n", PRESENT_REPEAT_DEFAULT); return 0; }}\n')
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


if __name__ == '__main__':
    unittest.main()
