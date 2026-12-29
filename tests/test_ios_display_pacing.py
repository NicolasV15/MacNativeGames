"""iPhone / iPad pacing: mtl_display_hz never exceeds the display link that signals the game's vsync (a ProMotion
screen reports 120 while the link runs at 60). A source check: the iOS branch needs a device to run."""
import re
import unittest
from pathlib import Path

TOTK = Path(__file__).resolve().parents[1] / 'games/totk'


class IosDisplayPacingTests(unittest.TestCase):
    def test_the_link_rate_defaults_to_60_and_caps_by_screen(self):
        src = (TOTK / 'runtime/frontend_ios.m').read_text()
        self.assertIn('#define TOTK_IOS_LINK_HZ 60', src)
        self.assertIn('static _Atomic int g_ios_link_hz = TOTK_IOS_LINK_HZ;', src)
        self.assertIn('return want > scr ? scr : want;', src)
        self.assertIn('int front_display_link_hz(void) { return atomic_load(&g_ios_link_hz); }', src)
        self.assertIn('void runtime_ios_sync_link_hz(void)', src)

    def test_display_hz_is_capped_by_the_link_on_ios(self):
        src = (TOTK / 'third_party/d2r_gfx/gfx/nvn/nvn_mtl.m').read_text()
        body = re.search(r'^int mtl_display_hz\(void\) \{\n(.*?)^\}', src, re.S | re.M).group(1)
        ios = body.split('#else', 1)[1].split('#endif', 1)[0]
        self.assertIn('maximumFramesPerSecond', ios)
        self.assertIn('front_display_link_hz()', ios)
        self.assertIn('int mtl_display_holds_any(void) { return mtl_display_hz() == 120; }', src)

    def test_shell_port_does_not_reference_zelda_only_link_or_lock_symbols(self):
        main = (TOTK / 'ios/Sources/main.m').read_text()
        # Both declaration and call of runtime_ios_sync_link_hz / nvn_fps_lock_set must be gated by #if !SHELL_PORT
        self.assertRegex(main, r'#if !SHELL_PORT\s+void runtime_ios_sync_link_hz\(void\);\s+void nvn_fps_lock_set\(int fps\);\s+#endif')
        start = main[main.index('- (void)prepareAndStart {'):main.index('- (void)boot {')]
        self.assertRegex(start, r'#if !SHELL_PORT\s+runtime_ios_sync_link_hz\(\);\s+#endif')
        display = re.search(r'static void apply_display_settings\(void\) \{.*?\n\}', main, re.S).group(0)
        self.assertRegex(display, r'#if !SHELL_PORT\s+const char \*fps_lock = getenv\("TOTK_FPS_LOCK"\);\s+nvn_fps_lock_set\(0\);\s+if \(fps_lock && \*fps_lock\) nvn_fps_lock_set\(atoi\(fps_lock\)\);\s+#endif')

    def test_touch_fps_button_reflects_and_switches_40_and_120_fps(self):
        pad = (TOTK / 'ios/Sources/touch_pad.m').read_text()
        self.assertIn('static int touch_current_fps(void)', pad)
        cur_fn = pad[pad.index('static int touch_current_fps(void)'):]
        cur_fn = cur_fn[:cur_fn.index('\n}\n')]
        self.assertIn('runtime_phone_fps() == 30', cur_fn)
        self.assertIn('nvn_fps_lock()', cur_fn)
        self.assertIn('front_display_link_hz()', cur_fn)
        sw = pad[pad.index('- (void)switchFrameRate {'):]
        sw = sw[:sw.index('\n}\n')]
        self.assertIn('#if !SHELL_PORT', sw)
        self.assertIn('front_display_link_hz()', sw)
        self.assertIn('cur == 30 ? 40 : cur == 40 ? 60 : cur == 60 ? 120 : 30', sw)
        self.assertIn('nvn_fps_lock_set(0);', sw)
        self.assertIn('nvn_fps_lock_set(fps);', sw)
        draw = pad[pad.index('- (void)drawRect:(CGRect)rect {'):]
        self.assertIn('int curFps = touch_current_fps();', draw)
        self.assertIn('[NSString stringWithFormat:@"%d", curFps]', draw)

    def test_apply_display_settings_clears_null_profile_env_while_preserving_launch_overrides(self):
        main = (TOTK / 'ios/Sources/main.m').read_text()
        display = re.search(r'static void apply_display_settings\(void\) \{.*?\n\}', main, re.S).group(0)
        zelda = display[display.index('#if TOTK_USE_PROFILES'):display.index('#else', display.index('#if TOTK_USE_PROFILES'))]
        self.assertIn('static NSSet<NSString *> *externalEnvKeys;', zelda)
        self.assertIn('if (getenv(env.v[i].name) != NULL) [found addObject:@(env.v[i].name)];', zelda)
        self.assertIn('if ([externalEnvKeys containsObject:@(env.v[i].name)]) continue;', zelda)
        self.assertIn('if (env.v[i].value) setenv(env.v[i].name, env.v[i].value, 1);', zelda)
        self.assertIn('else unsetenv(env.v[i].name);', zelda)


if __name__ == '__main__':
    unittest.main()
