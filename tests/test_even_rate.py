"""The unlocked frame rate on ProMotion: the fastest of 120 / 80 / 60 / 48 / 40 the machine keeps up with (nvn_even_rate.h)."""
import json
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
        for name, flags in (('totk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1']),
                            ('oot', ['-DGAME_OOT=1']),
                            ('totk_ns1', [])):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                probe = Path(tmp) / f'probe_{name}'
                subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', f'-I{NVN}',
                                *flags, str(ROOT / 'tests/even_rate_probe.c'), '-lm', '-o', str(probe)], check=True)
                run = subprocess.run([str(probe)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                data = json.loads(run.stdout)
                self.assertEqual(data['bad'], 0, run.stdout)
                self.assertAlmostEqual(data['speed_ratio'], 1.0, places=2)

    def test_unlocked_promotion_wiring_and_benchmark_isolation(self):
        hle = (NVN / 'hle_nvn.c').read_text()
        mtl = (NVN / 'nvn_mtl.m').read_text()
        self.assertIn('#if defined(GAME_OOT) || defined(GAME_TOTK2)\nenum { EVEN_RATE_DEFAULT = 1 };\n#else\nenum { EVEN_RATE_DEFAULT = 0 };\n#endif', hle)
        self.assertIn('EVEN_RATE_DEFAULT && !getenv("TOTK_BENCH_FRAMES")', hle,
                      'automated benchmarks stay uncapped unless TOTK_EVEN_RATE=1 is explicitly set')
        self.assertIn('OWN_CLOCK_DEFAULT && !getenv("TOTK_BENCH_FRAMES")', hle,
                      '60 Hz benchmark runs keep standard display-link pacing unless TOTK_OWN_CLOCK=1 is explicitly set')
        self.assertIn('if (even_on() && g_uncapped && period && mtl_link_active() && !atomic_load(&g_fps_lock) && mfx_enabled() == MFX_OFF '
                      '&& !runtime_cutscene_fps() && !runtime_game_fps_limit() && !dm_detclock_enabled() && !mtl_vr_active() && mtl_display_holds_any()) {', hle)
        # Regression (#2): <40 cap disables even_rate instead of bumping to 40
        self.assertIn('cap >= NVN_EVEN_MIN ? nvn_even_step(', hle)
        self.assertIn('const int disp_hz = mtl_display_hz(), max_hz = disp_hz > 0 && disp_hz < 120 ? disp_hz : 120;', hle)
        # Regression (#3): present_cfg uses physical display max refresh rate for uncapped_cap, never dynamic mtl_link_hz
        cfg = hle[hle.index('static void present_cfg(const win_t *o) {'):hle.index('static unsigned present_ticks(const win_t *o) {')]
        self.assertIn('int scr = mtl_link_hz(), phys = mtl_display_hz(); g_cfg_scr = scr; g_cfg_phys = phys;', cfg)
        self.assertIn('int max_scr = phys > 0 ? phys : scr;', cfg)
        self.assertIn('if (g_uncapped) { g_hz = uncapped_cap(max_scr);', cfg)
        self.assertNotIn('uncapped_cap(scr)', cfg, 'dynamic link rate must never become the uncapped display ceiling')
        # Regression (#5): MetalFX interpolation switch clears residual even_rate state
        self.assertIn('void nvn_even_reset(void)', hle)
        self.assertIn('nvn_even_reset();', mtl)

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_default_policy_macros_per_game(self):
        """Verify preprocessor defaults: ON for GAME_TOTK2 and GAME_OOT, OFF for Switch 1 totk."""
        hle = (NVN / 'hle_nvn.c').read_text()
        start = hle.index('#if defined(GAME_OOT) || defined(GAME_TOTK2)\nenum { EVEN_RATE_DEFAULT = 1 };')
        snippet = hle[start:hle.index('#endif', start) + len('#endif')]
        src = f'#include <stdio.h>\n{snippet}\nint main(void) {{ printf("%d\\n", EVEN_RATE_DEFAULT); return 0; }}\n'
        for name, flags, expected in (('totk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1'], '1'),
                                      ('oot', ['-DGAME_OOT=1'], '1'),
                                      ('totk_ns1', [], '0')):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                cfile, exe = Path(tmp) / 'check.c', Path(tmp) / 'check'
                cfile.write_text(src)
                subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', *flags, str(cfile), '-o', str(exe)], check=True)
                out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.strip()
                self.assertEqual(out, expected)


if __name__ == '__main__':
    unittest.main()
