"""Link moves and enemy shield rumble (games/totk/runtime/link_moves.h, foes.h, feedback_game.h) on Tears of the Kingdom
Nintendo Switch 2 Edition (GAME_TOTK2) and 1.4.3 (TOTK_GAME_V143).

Cross-verified between NS1 1.4.3 and NS2 1.4.3 main ELFs:
- GameActor vtable (FOE_ACTOR_CLASS): 0x3633078 (v143) -> 0x3776860 (tk2)
- ASComponent vtable (MOVE_ANIMATION_VTABLE): 0x3947c00 (v143) -> 0x3a8cd40 (tk2)
- as::Controller vtable (MOVE_PLAYER_VTABLE): 0x3923f00 (v143) -> 0x3a69008 (tk2)
- Actor/animation struct offsets (+0x218, +0x2b4, +0x228, +0x40, +0x70, +0x58, +0xf0, +0xbac, +0xbb0, +0x164, +0x168)
  and AS/Player.root.asb.zs are identical between NS1 1.4.3 and NS2 1.4.3.
No game content, no controller required."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'games/totk/runtime'


def code(path):
    return re.sub(r'/\*.*?\*/', '', path.read_text(), flags=re.S)


class Tk2LinkRumbleWiring(unittest.TestCase):
    def test_link_moves_offsets(self):
        text = code(RUNTIME / 'link_moves.h')
        self.assertRegex(text, r'#if defined\(GAME_TOTK2\)')
        tk2 = text.split('#if defined(GAME_TOTK2)')[1].split('#else')[0]
        v143 = text.split('#if defined(GAME_TOTK2)')[1].split('#else')[1].split('#endif')[0]
        self.assertIn('MOVE_ANIMATION_VTABLE = 0x3a8cd40', tk2)
        self.assertIn('MOVE_PLAYER_VTABLE = 0x3a69008', tk2)
        self.assertIn('MOVE_ANIMATION_VTABLE = 0x3947c00', v143)
        self.assertIn('MOVE_PLAYER_VTABLE = 0x3923f00', v143)

    def test_foes_guard_and_offsets(self):
        text = code(RUNTIME / 'foes.h')
        self.assertIn('#if defined(TOTK_GAME_V143) || defined(GAME_TOTK2)', text)
        self.assertNotIn('#if !TARGET_OS_IPHONE && (defined(TOTK_GAME_V143) || defined(GAME_TOTK2))', text)
        self.assertIn('#if TARGET_OS_IPHONE && !defined(FOES_HAVE_SCAN_HELPERS)', text)
        self.assertIn('vm_read_overwrite', text)
        tk2 = text.split('#if defined(GAME_TOTK2)')[1].split('#else')[0]
        v143 = text.split('#if defined(GAME_TOTK2)')[1].split('#else')[1].split('#endif')[0]
        self.assertIn('FOE_ACTOR_CLASS = 0x3776860', tk2)
        self.assertIn('FOE_ACTOR_NAME = TOTK2_ACTOR_NAME', tk2)
        self.assertIn('FOE_ACTOR_POS = 0x2b4', tk2)
        self.assertIn('FOE_ACTOR_CLASS = 0x3633078', v143)
        self.assertIn('ALIAS_START', text)
        self.assertIn('pthread_mutex_lock(&memory_lock);', text)
        self.assertIn('pthread_mutex_unlock(&memory_lock);', text)
        self.assertIn('if (whole && found && foes_hi) last = -100;', text)

    def test_feedback_game_enables_moves_for_tk2(self):
        text = code(RUNTIME / 'feedback_game.h')
        self.assertIn('#if TARGET_OS_OSX || TARGET_OS_IPHONE', text)
        self.assertIn('#if !FEEDBACK_PULSE', text)
        self.assertIn('runtime_phone_rumble_set', text)
        self.assertIn('UIApplicationDidBecomeActiveNotification', text)
        self.assertIn('vm_read_overwrite', text)
        self.assertIn('bow_modules_ready()', text)
        self.assertIn('void runtime_feedback_modules_ready(void)', text)
        avail = text.split('int runtime_moves_available(void) {')[1].split('}')[0]
        self.assertIn('defined(TOTK_GAME_V143) || defined(GAME_TOTK2)', avail)
        self.assertIn('static BowTotkCache bowPlayer;', text)
        tk2_bow = text.split('#elif defined(GAME_TOTK2)')[1].split('#else')[0]
        self.assertIn('&bowPlayer', tk2_bow)
        self.assertIn('runtime_save_opened()', tk2_bow)
        self.assertIn('if (bow == BOW_UNKNOWN || (hitAt && runtime_now_ns() - hitAt > 80000000ull)) hitAt = 0;', text)
        self.assertIn('moves_look(state);', text.split('#if defined(TOTK_GAME_V143) || defined(GAME_TOTK2)')[-1])

    def test_ios_bow_watch_defers_until_modules_ready_and_null_safe_lookup(self):
        fb = code(RUNTIME / 'feedback_game.h')
        bow_now = fb.split('static int bow_state_now(void) {')[1].split('#if defined(GAME_BOTW190)')[0]
        self.assertIn('if (!bow_modules_ready()) return BOW_UNKNOWN;', bow_now)
        probe_start = fb.split('static void bow_probe_start(void) {')[1].split('static void triggers_apply(')[0]
        self.assertIn('if (!bow_modules_ready()) return;', probe_start)
        loader = code(RUNTIME / 'loader.c')
        lookup = loader.split('uint8_t *runtime_module_base(const char *name){')[1].split('int runtime_modules_ready(void)')[0]
        self.assertIn('if(!name)return NULL;', lookup)
        self.assertIn('modules[i].name&&!strcmp(modules[i].name,name)', lookup)
        self.assertIn('__atomic_store_n(&module_count,nm,__ATOMIC_RELEASE);', loader)
        self.assertIn('__atomic_store_n(&modules_ready,1,__ATOMIC_RELEASE);', loader)
        self.assertIn('runtime_feedback_modules_ready();', loader)


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs macOS and Xcode command line tools')
class Tk2LinkRumbleProbes(unittest.TestCase):
    def _run_c_test(self, src, expected, *defines):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / 'probe'
            cmd = ['xcrun', 'clang', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
                   '-I' + str(RUNTIME), *defines, str(ROOT / src), '-lm', '-o', str(exe)]
            build = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn(expected, run.stdout)

    def test_link_moves_v143(self):
        self._run_c_test('tests/test_link_moves.c', 'link_moves: ok', '-DTOTK_GAME_V143=1')

    def test_link_moves_tk2(self):
        self._run_c_test('tests/test_link_moves.c', 'link_moves: ok', '-DGAME_TOTK2=1', '-DGAME_NS2=1')

    def test_foes_probe_v143(self):
        self._run_c_test('tests/foes_probe.c', 'foes_probe: ok', '-DTOTK_GAME_V143=1')

    def test_foes_probe_tk2(self):
        self._run_c_test('tests/foes_probe.c', 'foes_probe: ok', '-DGAME_TOTK2=1', '-DGAME_NS2=1')

    def test_foes_probe_locked_scan_ranges_v143(self):
        self._run_c_test('tests/foes_probe.c', 'foes_probe: ok', '-DTOTK_GAME_V143=1', '-DFOES_TEST_LOCKED_SCAN_RANGES=1')

    def test_foes_probe_locked_scan_ranges_tk2(self):
        self._run_c_test('tests/foes_probe.c', 'foes_probe: ok', '-DGAME_TOTK2=1', '-DGAME_NS2=1', '-DFOES_TEST_LOCKED_SCAN_RANGES=1')

    def test_runtime_module_base_null_safety_probe(self):
        loader_text = (RUNTIME / 'loader.c').read_text()
        m = re.search(r'uint8_t \*runtime_module_base\(const char \*name\)\{.*?^int runtime_modules_ready\(void\)\{.*?\}',
                      loader_text, flags=re.S | re.M)
        self.assertIsNotNone(m, 'runtime_module_base / runtime_modules_ready not found in loader.c')
        probe_c = f"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef struct {{ const char *name; uint8_t *base; }} Module;
static Module modules[4];
static unsigned module_count;
static int modules_ready;
{m.group(0)}
int main(void) {{
    uint8_t fake_main[16] = {{0}};
    assert(!runtime_modules_ready());
    assert(runtime_module_base("main") == NULL);
    assert(runtime_module_base(NULL) == NULL);
    /* Simulate partially-populated module table with NULL name entries before main is registered. */
    modules[0].name = NULL; modules[0].base = NULL;
    modules[1].name = NULL; modules[1].base = NULL;
    __atomic_store_n(&module_count, 2, __ATOMIC_RELEASE);
    assert(runtime_module_base("main") == NULL);
    assert(runtime_module_base(NULL) == NULL);
    modules[1].name = "main";
    __atomic_store_n(&modules[1].base, fake_main, __ATOMIC_RELEASE);
    __atomic_store_n(&modules_ready, 1, __ATOMIC_RELEASE);
    assert(runtime_modules_ready() == 1);
    assert(runtime_module_base("main") == fake_main);
    assert(runtime_module_base("sdk") == NULL);
    assert(runtime_module_base(NULL) == NULL);
    puts("module_lookup: ok");
    return 0;
}}
"""
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / 'module_lookup_probe.c'
            exe = Path(directory) / 'module_lookup_probe'
            src.write_text(probe_c)
            cmd = ['xcrun', 'clang', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
                   '-fsanitize=undefined', '-fno-sanitize-recover=all', str(src), '-o', str(exe)]
            build = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('module_lookup: ok', run.stdout)

    def test_ios_arm64_syntax(self):
        sdk = subprocess.run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], capture_output=True, text=True)
        if sdk.returncode != 0:
            self.skipTest('iphoneos SDK not installed')
        nvn = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn'
        inc = ['-I' + str(RUNTIME), '-I' + str(nvn), '-I' + str(nvn / 'include')]
        base = ['xcrun', '-sdk', 'iphoneos', 'clang', '-arch', 'arm64', '-miphoneos-version-min=26.0',
                '-std=gnu11', '-fsyntax-only', '-Werror=implicit-function-declaration', '-Werror=return-type',
                *inc, '-DGAME_TOTK_RT=1', '-DGAME_TOTK2=1', '-DGAME_NS2=1']
        for src, extra in (('gamepad_feedback.m', ['-fobjc-arc']), ('services.c', [])):
            res = subprocess.run([*base, *extra, str(RUNTIME / src)], capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f'{src}: {res.stdout}{res.stderr}')


if __name__ == '__main__':
    unittest.main()
