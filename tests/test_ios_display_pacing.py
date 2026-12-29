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
        self.assertIn('int front_host_screen_max_hz(void)', src)
        self.assertIn('void runtime_ios_sync_link_hz(void)', src)

    def test_display_hz_is_capped_by_the_link_on_ios(self):
        src = (TOTK / 'third_party/d2r_gfx/gfx/nvn/nvn_mtl.m').read_text()
        body = re.search(r'^int mtl_display_hz\(void\) \{\n(.*?)^\}', src, re.S | re.M).group(1)
        ios = body.split('#else', 1)[1].split('#endif', 1)[0]
        self.assertIn('front_host_screen_max_hz()', ios)
        self.assertIn('front_display_link_hz()', ios)
        self.assertNotIn('UIScreen', ios)
        self.assertNotIn('mainScreen', ios)
        self.assertNotIn('maximumFramesPerSecond', ios)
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

    def test_mfx_interp_selector_and_persistence_are_wired(self):
        adv = (TOTK / 'ios/Sources/advanced_view.m').read_text()
        self.assertRegex(
            adv,
            r'#if !SHELL_PORT\s+if \(screen_has_120hz\(\) && mfx_interp_supported\(\)\) \{\s+_mfxInterp = \[self segments:@\[T\(@"关", @"Off"\), @"40→80", @"60→120", T\(@"不限", @"Max"\)\] action:@selector\(mfxInterpChanged\)\];',
        )
        self.assertIn('@available(iOS 26.0, *)', adv)
        self.assertIn('MTLCreateSystemDefaultDevice()', adv)
        self.assertIn('[MTLFXFrameInterpolatorDescriptor supportsDevice:dev]', adv)
        self.assertIn('[MTLFXFrameInterpolatorDescriptor supportsMetal4FX:dev]', adv)
        self.assertIn('front_host_screen_max_hz() >= 120', adv)
        self.assertNotIn('UIScreen.mainScreen.maximumFramesPerSecond', adv)
        self.assertIn('static const int modes[] = {0, 40, 60, 120};', adv)
        settings = (TOTK / 'ios/Sources/picture_settings.m').read_text()
        self.assertIn('pp_profile_picture_for(PP_PERFORMANCE, PP_THIS_GAME, &pic);', settings)
        self.assertIn('pp_profile_picture_for(p, PP_THIS_GAME, &pic);', settings)
        self.assertEqual(settings.count('TOTK_CUSTOM_MFX_INTERP'), 2)

    def test_mfx_interp_graceful_fallback_on_ios(self):
        mfx_all = (TOTK / 'third_party/d2r_gfx/gfx/nvn/totk_mfx.m').read_text()
        mfx = mfx_all[mfx_all.index('#else\n\n#define MFX_OUT'):]
        self.assertIn('static int mfx_ios_gpu_supported(id<MTLDevice> dev)', mfx)
        self.assertIn('[MTLFXFrameInterpolatorDescriptor supportsDevice:dev]', mfx)
        self.assertIn('[MTLFXFrameInterpolatorDescriptor supportsMetal4FX:dev]', mfx)
        init_fn = mfx[mfx.index('static void mfx_init(void)'):mfx.index('static _Atomic int g_cutscene;')]
        self.assertIn('if (v != MFX_OFF && !mfx_ios_gpu_supported(nil))', init_fn)
        self.assertIn('v = MFX_OFF;', init_fn)
        set_start = mfx.index('void mfx_set(int m)')
        set_fn = mfx[set_start:mfx.index('int mfx_latch(void)', set_start)]
        self.assertIn('if (v != MFX_OFF && !mfx_ios_gpu_supported(g.dev))', set_fn)
        ensure = mfx[mfx.index('static void ensure_fi('):mfx.index('static int inv4(')]
        self.assertIn('#if (defined(GAME_SPLR) && !TARGET_OS_IPHONE) || TARGET_OS_IPHONE', ensure)
        self.assertIn('[MTLFXFrameInterpolatorDescriptor supportsDevice:g.dev]', ensure)
        self.assertIn('mfx_set(MFX_OFF);', ensure)
        prep_start = mfx.index('int mfx_frame_prepare(')
        prep = mfx[prep_start:mfx.index('void mfx_frame_abort(', prep_start)]
        self.assertIn('#if (defined(GAME_SPLR) && !TARGET_OS_IPHONE) || TARGET_OS_IPHONE', prep)
        self.assertIn('if (!g.fi) {', prep)

    def test_live_fps_switch_disables_mfx_and_clears_non_external_present_hz(self):
        main = (TOTK / 'ios/Sources/main.m').read_text()
        self.assertIn('static BOOL presentHzFromEnvironment;', main)
        launch = main[main.index('didFinishLaunchingWithOptions'):]
        self.assertLess(
            launch.index('presentHzFromEnvironment=getenv("DM_PRESENT_HZ")!=NULL;'),
            launch.index('apply_settings();'),
        )
        quick = main[main.index('static void quick_apply_fps(int fps)'):main.index('static const int kQuickHudModes')]
        self.assertIn('unsetenv("TOTK_MFX");', quick)
        self.assertIn('mtl_mfx_interp_set(0);', quick)
        self.assertIn('if (!presentHzFromEnvironment) unsetenv("DM_PRESENT_HZ");', quick)
        self.assertIn('runtime_ios_sync_link_hz();', quick)
        self.assertIn('mtl_present_hz_refresh();', quick)

        pad = (TOTK / 'ios/Sources/touch_pad.m').read_text()
        sw = pad[pad.index('- (void)switchFrameRate {'):]
        sw = sw[:sw.index('\n}\n')]
        self.assertIn('unsetenv("TOTK_MFX");', sw)
        self.assertIn('mtl_mfx_interp_set(0);', sw)
        self.assertIn('if (!totk_ios_present_hz_external()) unsetenv("DM_PRESENT_HZ");', sw)
        self.assertIn('runtime_ios_sync_link_hz();', sw)
        self.assertIn('mtl_present_hz_refresh();', sw)

        nvn = (TOTK / 'third_party/d2r_gfx/gfx/nvn/nvn_mtl.m').read_text()
        self.assertIn('void mtl_mfx_interp_set(int mode) { mfx_set(mode); }', nvn)
        self.assertIn('void mtl_present_hz_refresh(void)', nvn)
        self.assertIn('if (nvn_present_hz_refresh) nvn_present_hz_refresh();', nvn)
        hle = (TOTK / 'third_party/d2r_gfx/gfx/nvn/hle_nvn.c').read_text()
        self.assertIn('void nvn_present_hz_refresh(void)', hle)
        self.assertIn('g_cfg_dirty', hle)

    def test_ns2_zelda_profile_notes_and_advanced_descriptions_reflect_ns2(self):
        start = (TOTK / 'ios/Sources/start_screen.m').read_text()
        show = start[start.index('- (void)showProfile {'):start.index('- (void)resolutionChanged:')]
        ns2_block = show[show.index('#if defined(GAME_TOTK2) || defined(GAME_BOTW2)'):]
        ns2_block = ns2_block[:ns2_block.index('#endif')]
        self.assertIn('1920×1080', ns2_block)
        self.assertIn('2560×1440', ns2_block)
        self.assertIn('1280×720', ns2_block)
        self.assertIn('960×540', ns2_block)
        self.assertNotIn('1600×900', ns2_block)

        adv = (TOTK / 'ios/Sources/advanced_view.m').read_text()
        self.assertIn('#if defined(GAME_TOTK2) || defined(GAME_BOTW2)', adv)
        self.assertIn('up to 2560×1440 docked', adv)
        self.assertIn('#elif defined(GAME_TOTK2) || defined(GAME_BOTW2)', adv)


if __name__ == '__main__':
    unittest.main()
