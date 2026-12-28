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
        for name, flags in (('totk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1']),
                            ('oot', ['-DGAME_OOT=1']),
                            ('totk_ns1', [])):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                exe = Path(tmp) / f'probe_{name}'
                subprocess.run(['xcrun', 'clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', str(NVN),
                                *flags, str(ROOT / 'tests/present_repeat_probe.c'), '-lm', '-o', str(exe)], check=True)
                run = subprocess.run([str(exe)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stdout)
                self.assertNotIn('FAIL', run.stdout)

    def test_wiring(self):
        mtl = (NVN / 'nvn_mtl.m').read_text()
        fits = mtl[mtl.index('static int repeat_fits(double period) {'):mtl.index('static void present_again(')]
        self.assertIn('mfx_enabled() || hdr_on() || nogpu() || !g_blit_pso', fits)
        self.assertIn('nvn_repeat_ticks(mtl_link_hz(), front_display_variable(), period)', fits)
        self.assertIn('!(i == g_pring_last && present_repeat_on())', mtl, 'the picture shown again is never written meanwhile')
        self.assertIn('#if defined(GAME_OOT) || defined(GAME_TOTK2)\nenum { PRESENT_REPEAT_DEFAULT = 1 };\n#else\nenum { PRESENT_REPEAT_DEFAULT = 0 };\n#endif', mtl)
        link_hz = mtl[mtl.index('int mtl_link_hz(void) {'):mtl.index('static _Atomic uint64_t g_present_stall_ns;')]
        self.assertIn('#if defined(GAME_OOT) || defined(GAME_TOTK2)\n    return nvn_pair_link_hz(hz, mfx_enabled() == MFX_40 ? 40 : 0, front_display_holds_80());',
                      link_hz, 'Switch 1 totk/botw 40+40 link rate stays untouched')

    @unittest.skipUnless(shutil.which('xcrun'), 'needs the Xcode command line tools')
    def test_default_policy_macros_per_game(self):
        """Verify preprocessor defaults: ON for GAME_TOTK2 and GAME_OOT, OFF for Switch 1 totk."""
        mtl = (NVN / 'nvn_mtl.m').read_text()
        start = mtl.index('#if defined(GAME_OOT) || defined(GAME_TOTK2)\nenum { PRESENT_REPEAT_DEFAULT = 1 };')
        snippet = mtl[start:mtl.index('#endif', start) + len('#endif')]
        src = f'#include <stdio.h>\n{snippet}\nint main(void) {{ printf("%d\\n", PRESENT_REPEAT_DEFAULT); return 0; }}\n'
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
