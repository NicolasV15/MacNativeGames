"""The unlocked frame rate on ProMotion: the fastest of 120 / 80 / 60 / 48 / 40 the machine keeps up with (nvn_even_rate.h)."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NVN = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn'


class EvenRate(unittest.TestCase):
    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_settles_on_the_fastest_rate_that_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / 'probe'
            subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', f'-I{NVN}',
                            str(ROOT / 'tests/even_rate_probe.c'), '-o', str(probe)], check=True)
            run = subprocess.run([str(probe)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_unlocked_promotion_wiring(self):
        hle = (NVN / 'hle_nvn.c').read_text()
        self.assertIn('#ifdef GAME_OOT\nenum { EVEN_RATE_DEFAULT = 1 };\n#else\nenum { EVEN_RATE_DEFAULT = 0 };\n#endif', hle)
        self.assertIn('nvn_policy_active(atomic_load(&g_even_on), getenv("TOTK_EVEN_RATE"), EVEN_RATE_DEFAULT, getenv("TOTK_BENCH_FRAMES"))', hle)
        self.assertIn('if (even_on() && g_uncapped && period && mtl_link_mode() == 1 && !atomic_load(&g_fps_lock) && mfx_enabled() == MFX_OFF '
                      '&& !runtime_cutscene_fps() && !runtime_game_fps_limit() && !dm_detclock_enabled() && mtl_display_holds_any()) {', hle)
        self.assertIn('if (cap >= NVN_EVEN_MIN)', hle, 'user cap < 40 bypasses even-rate')
        self.assertIn('int scr = mtl_link_hz(), phys = mtl_physical_display_hz();', hle, 'reads physical display Hz separately')
        self.assertIn('g_hz = uncapped_cap(phys);', hle, 'display cap uses physical display Hz strictly, never policy link Hz')


if __name__ == '__main__':
    unittest.main()
