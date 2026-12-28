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
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'probe'
            subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-pthread', '-I', str(NVN),
                            str(ROOT / 'tests/present_repeat_probe.c'), '-lm', '-o', str(exe)], check=True)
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
        self.assertIn('nvn_resolve_link_hz(s, even, pair_link_on(), mfx_enabled() == MFX_40)', mtl)
        self.assertIn('nvn_repeat_claim_slot(&g_repeat, g_pring_tk, g_pring_busy, PRING_N, g_pq_read, present_repeat_on())', mtl)
        self.assertIn('nvn_repeat_publish(&g_repeat, submitted, interp, ring, PRING_N, g_pring_tk', mtl)
        self.assertIn('nvn_outup_key_match(&last_key, &cur)', mtl)
        self.assertIn('static _Atomic uint64_t g_link_tick_ns;', mtl)
        self.assertIn('static pthread_mutex_t g_pres_mu = PTHREAD_MUTEX_INITIALIZER;', mtl)
        self.assertIn('#ifdef GAME_OOT\nenum { PRESENT_REPEAT_DEFAULT = 1 };\n#else\nenum { PRESENT_REPEAT_DEFAULT = 0 };', mtl)


if __name__ == '__main__':
    unittest.main()
