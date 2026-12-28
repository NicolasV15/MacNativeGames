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
        for name, flags in (('botw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1']),
                            ('oot', ['-DGAME_OOT=1']),
                            ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1']),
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
        self.assertIn('#if defined(GAME_OOT) || (defined(GAME_BOTW2) && !TARGET_OS_IPHONE)\nenum { EVEN_RATE_DEFAULT = 1 };\n#else\nenum { EVEN_RATE_DEFAULT = 0 };\n#endif', hle)
        self.assertIn('nvn_policy_active(atomic_load(&g_even_on), getenv("TOTK_EVEN_RATE"), EVEN_RATE_DEFAULT, getenv("TOTK_BENCH_FRAMES"))', hle,
                      'automated benchmarks stay uncapped unless TOTK_EVEN_RATE=1 is explicitly set')
        self.assertIn('if (even_on() && g_uncapped && period && mtl_link_mode() == 1 && !atomic_load(&g_fps_lock) && mfx_enabled() == MFX_OFF '
                      '&& !runtime_cutscene_fps() && !runtime_game_fps_limit() && !dm_detclock_enabled() && mtl_display_holds_any()) {', hle,
                      'adaptive even-rate is restricted to DM_PRESENT_LINK == 1')
        self.assertIn('if (cap >= NVN_EVEN_MIN)', hle, 'user cap < 40 (TOTK_UNCAPPED_HZ=30..39) bypasses even-rate')
        self.assertIn('int scr = mtl_link_hz(), phys = mtl_physical_display_hz();', hle, 'reads physical display Hz separately')
        self.assertIn('g_hz = uncapped_cap(phys);', hle, 'TOTK_UNCAPPED_HZ=display uses physical display Hz strictly, avoiding self-feedback')

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_default_policy_macros_per_game(self):
        """Verify preprocessor defaults: ON for GAME_BOTW2 (macOS) and GAME_OOT, OFF for botw190, totk2, totk NS1, and iOS."""
        hle = (NVN / 'hle_nvn.c').read_text()
        start = hle.index('#if defined(GAME_OOT) || (defined(GAME_BOTW2) && !TARGET_OS_IPHONE)\nenum { EVEN_RATE_DEFAULT = 1 };')
        snippet = hle[start:hle.index('#endif', start) + len('#endif')]
        src = (f'#include <stdio.h>\n#ifdef TEST_IOS\n#undef TARGET_OS_IPHONE\n#define TARGET_OS_IPHONE 1\n#elif !defined(TARGET_OS_IPHONE)\n#define TARGET_OS_IPHONE 0\n#endif\n'
               f'{snippet}\nint main(void) {{ printf("%d\\n", EVEN_RATE_DEFAULT); return 0; }}\n')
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
