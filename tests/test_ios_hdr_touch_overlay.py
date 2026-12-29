"""Track 0-B: iOS OLED HDR/EDR, Stage Manager screen sync, in-game quick settings drawer,
and customizable touch controls (with SHELL_PORT symbol isolation checks)."""
import json
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOTK = ROOT / 'games/totk'
TOOLS = TOTK / 'ios/tools'
sys.path.insert(0, str(TOOLS))
import build_ipa  # noqa: E402
import settings_strings  # noqa: E402


def _has_iphoneos_sdk():
    if sys.platform != 'darwin' or not shutil.which('xcrun'):
        return False
    r = subprocess.run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip())


class IosHdrAndScreenSyncTests(unittest.TestCase):
    def setUp(self):
        self.front = (TOTK / 'runtime/frontend_ios.m').read_text()
        self.mac = (TOTK / 'runtime/frontend.m').read_text()
        self.main = (TOTK / 'ios/Sources/main.m').read_text()

    def test_edr_headroom_and_surface_contract_match_macos(self):
        # Match macOS frontend.m's FP16 extended linear sRGB surface contract
        self.assertIn('MTLPixelFormatRGBA16Float', self.mac)
        self.assertIn('kCGColorSpaceExtendedLinearSRGB', self.mac)
        self.assertIn('MTLPixelFormatRGBA16Float', self.front)
        self.assertIn('kCGColorSpaceExtendedLinearSRGB', self.front)
        self.assertIn('wantsExtendedDynamicRangeContent', self.front)
        self.assertIn('getenv("TOTK_HDR")', self.front)
        self.assertIn('potentialEDRHeadroom', self.front)
        self.assertIn('currentEDRHeadroom', self.front)
        self.assertIn('hdrSDRColorSpace', self.front)
        # front_hdr_headroom returns dynamic headroom instead of hardcoded 1.0f
        fn = self.front[self.front.index('float front_hdr_headroom(void)'):]
        fn = fn[:fn.index('\n}')]
        self.assertIn('atomic_load_explicit(&hdrHeadroom', fn)

    def test_stage_manager_and_external_display_screen_sync(self):
        self.assertIn('v.window.screen', self.front)
        self.assertIn('UIScreen.mainScreen', self.front)
        max_hz = self.front[self.front.index('static int ios_screen_max_hz(void)'):]
        max_hz = max_hz[:max_hz.index('\n}')]
        self.assertIn('ios_screen_for(hostView)', max_hz)
        self.assertNotIn('UIScreen.mainScreen.maximumFramesPerSecond', max_hz)
        sync = self.front[self.front.index('void runtime_ios_sync_drawable(UIView *host)'):]
        sync = sync[:sync.index('\n}\n')]
        self.assertIn('ios_screen_for(host)', sync)
        self.assertIn('ios_hdr_update(host);', sync)
        self.assertIn('runtime_ios_sync_safe_area(host);', sync)
        self.assertIn('displayLink.preferredFrameRateRange=CAFrameRateRangeMake(hz,hz,hz);', sync)
        # TOTKMetalView resyncs drawable on layoutSubviews and didMoveToWindow on iOS too
        metal_view = self.main[self.main.index('@implementation TOTKMetalView'):]
        metal_view = metal_view[:metal_view.index('@end')]
        self.assertIn('- (void)layoutSubviews', metal_view)
        self.assertIn('- (void)didMoveToWindow', metal_view)
        self.assertNotIn('#if TARGET_OS_VISION', metal_view)
        # Quick drawer reads hostView's window.screen / front_host_screen_max_hz() before being added to the window
        self.assertIn('int front_host_screen_max_hz(void)', self.front)
        qmax = self.main[self.main.index('static int quick_screen_max_hz(UIView *view)'):self.main.index('static int quick_current_fps(void)')]
        self.assertIn('front_host_screen_max_hz()', qmax)
        self.assertNotIn('UIScreen.mainScreen', qmax)
        self.assertIn('initWithFrame:(CGRect)frame hostView:(UIView *)hostView', self.main)
        self.assertIn('initWithFrame:self.view.bounds hostView:(self.gameView ?: self.view)', self.main)
        self.assertIn('quick_screen_max_hz(self.window ? self : _hostView)', self.main)


class InGameQuickDrawerAndActiveIdTests(unittest.TestCase):
    def setUp(self):
        self.main = (TOTK / 'ios/Sources/main.m').read_text()

    def test_mng_active_start_game_ids(self):
        idx_start = self.main.index('didFinishLaunchingWithOptions')
        idx_end = self.main.index('TOTK_LOCALE', idx_start)
        block = self.main[idx_start:idx_end]
        for expected in (
            '#if defined(GAME_TOTK2)\n    mng_active_start(@"tk2", mng_active_version());',
            '#elif defined(GAME_BOTW2)\n    mng_active_start(@"bw2", mng_active_version());',
            '#elif defined(GAME_BOTW)\n    mng_active_start(@"botw", mng_active_version());',
            '#ifdef GAME_INBOX_ID',
            'mng_active_start(@GAME_INBOX_ID, mng_active_version());',
            'mng_active_start(@"acnh", mng_active_version());',
            'mng_active_start(@"odyssey", mng_active_version());',
            'mng_active_start(@"pla", mng_active_version());',
            'mng_active_start(@"totk", mng_active_version());',
        ):
            self.assertIn(expected, block)

    def test_runtime_settings_toggle_and_drawer_controls(self):
        self.assertIn('@interface TOTKQuickDrawerView : UIView', self.main)
        self.assertIn('UIBlurEffectStyleSystemChromeMaterialDark', self.main)
        self.assertIn('fps_overlay_value()', self.main)
        self.assertIn('dm_thermal_now()', self.main)
        self.assertIn('vi.phys_footprint', self.main)
        self.assertIn('fps_overlay_set_hud_mode(mode);', self.main)
        self.assertIn('@"30", @"40", @"60", @"120"', self.main)
        self.assertIn('TOTK_TOUCH_OPACITY', self.main)
        self.assertIn('TOTK_TOUCH_SCALE', self.main)
        self.assertIn('TOTK_TOUCH_LAYOUT', self.main)
        self.assertIn('TOTK_TOUCH_HIDDEN', self.main)
        self.assertIn('@"TOTKTouchPadConfigDidChange"', self.main)
        self.assertIn('runtime_capture_press()', self.main)
        toggle = self.main[self.main.index('void runtime_settings_toggle(void)'):]
        toggle = toggle[:toggle.index('\n}')]
        self.assertIn('quick_settings_toggle_main()', toggle)


class CustomizableTouchPadTests(unittest.TestCase):
    def setUp(self):
        self.pad = (TOTK / 'ios/Sources/touch_pad.m').read_text()

    def test_touch_customization_bounds_and_live_notification(self):
        self.assertIn('kDefaultOpacity = .32, kMinOpacity = .15, kMaxOpacity = .90;', self.pad)
        self.assertIn('kDefaultScale = 1.0, kMinScale = .75, kMaxScale = 1.35;', self.pad)
        self.assertIn('"TOTK_TOUCH_OPACITY"', self.pad)
        self.assertIn('"TOTK_TOUCH_SCALE"', self.pad)
        self.assertIn('"TOTK_TOUCH_LAYOUT"', self.pad)
        self.assertIn('"TOTK_TOUCH_HIDDEN"', self.pad)
        for layout in ('@"compact"', '@"edge"'):
            self.assertIn(layout, self.pad)
        self.assertIn('@"TOTKTouchPadConfigDidChange"', self.pad)
        self.assertIn('selector:@selector(configChanged:) name:kTouchConfigChangedNotification', self.pad)

    def test_compact_gear_button_calls_settings_toggle_clear_of_npad(self):
        self.assertIn('- (CGPoint)menuButton', self.pad)
        self.assertIn('a.size.width * .72', self.pad)
        self.assertIn('if ([self menuButtonAt:p]) { runtime_settings_toggle(); continue; }', self.pad)
        # Menu button is checked before adding touch to points/sticks so Npad hitboxes stay undisturbed
        tb = self.pad[self.pad.index('- (void)touchesBegan:'):self.pad.index('- (void)touchesMoved:')]
        self.assertLess(tb.index('[self menuButtonAt:p]'), tb.index('[points setObject:v forKey:t]'))


class SettingsBundleRowsTests(unittest.TestCase):
    def setUp(self):
        self.root = plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes())
        self.rows = {s['Key']: s for s in self.root['PreferenceSpecifiers'] if s.get('Key')}

    def test_hdr_and_touch_rows_defaults_and_flags(self):
        hdr = self.rows['TOTK_HDR']
        self.assertEqual(hdr['Type'], 'PSToggleSwitchSpecifier')
        self.assertIs(hdr['DefaultValue'], False)
        self.assertIs(hdr['TOTKPhone'], True)
        self.assertEqual(hdr.get('TOTKApp'), 'zelda_hdr')
        specs = self.root['PreferenceSpecifiers']
        hdr_idx = next(i for i, s in enumerate(specs) if s.get('Key') == 'TOTK_HDR')
        self.assertEqual(specs[hdr_idx - 1].get('Type'), 'PSGroupSpecifier')
        self.assertEqual(specs[hdr_idx - 1].get('TOTKApp'), 'zelda_hdr')

        op = self.rows['TOTK_TOUCH_OPACITY']
        self.assertEqual(op['DefaultValue'], '0.32')
        self.assertTrue(all(0.15 <= float(v) <= 0.90 for v in op['Values']))

        sc = self.rows['TOTK_TOUCH_SCALE']
        self.assertEqual(sc['DefaultValue'], '1.0')
        self.assertTrue(all(0.75 <= float(v) <= 1.35 for v in sc['Values']))

        lay = self.rows['TOTK_TOUCH_LAYOUT']
        self.assertEqual(lay['DefaultValue'], 'default')
        self.assertEqual(lay['Values'], ['default', 'compact', 'edge'])
        self.assertEqual(len(lay['Titles']), 3)

    def test_settings_strings_localization_and_panes(self):
        fr = json.loads((TOOLS / 'settings_fr.json').read_text())
        tables = settings_strings.tables(self.root, fr)
        for key in ('TOTK_HDR', 'TOTK_TOUCH_OPACITY', 'TOTK_TOUCH_SCALE', 'TOTK_TOUCH_LAYOUT'):
            title = self.rows[key]['Title']
            self.assertIn(title, tables['en'])
            self.assertIn(tables['en'][title], fr)
            for lang in ('en', 'fr'):
                self.assertNotRegex(tables[lang][title], settings_strings.CJK)
        for game, pane, expect_hdr in (
            ('totk', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'totk'), True),
            ('botw', build_ipa.botw_pane(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes())), True),
            ('ns2', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'ns2'), False),
            ('bananza', build_ipa.bananza_pane(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes())), False),
            ('acnh', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'acnh'), False),
            ('odyssey', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'odyssey'), False),
            ('pla', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'pla'), False),
            ('mk8dx', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'mk8dx'), False),
            ('rdr', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'rdr'), False),
            ('aocx', build_ipa.pane_for(plistlib.loads((TOTK / 'ios/Settings.bundle/Root.plist').read_bytes()), 'aocx'), False),
        ):
            keys = {s.get('Key') for s in pane['PreferenceSpecifiers'] if s.get('Key')}
            titles = {s.get('Title') for s in pane['PreferenceSpecifiers'] if s.get('Type') == 'PSGroupSpecifier'}
            for req in ('TOTK_TOUCH_OPACITY', 'TOTK_TOUCH_SCALE', 'TOTK_TOUCH_LAYOUT'):
                self.assertIn(req, keys, game)
            if expect_hdr:
                self.assertIn('TOTK_HDR', keys, game)
            else:
                self.assertNotIn('TOTK_HDR', keys, game)
                self.assertFalse(any('HDR' in (t or '') for t in titles), f'{game} leaked HDR group')


class IphoneOsCompileAndSymbolIsolationTests(unittest.TestCase):
    @unittest.skipUnless(_has_iphoneos_sdk(), 'requires macOS with iphoneos SDK')
    def test_arm64_werror_syntax_across_zelda_variants(self):
        inc = [
            '-I', str(TOTK / 'runtime'),
            '-I', str(TOTK / 'ios/Sources'),
            '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn'),
            '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn/include'),
        ]
        srcs = [
            str(TOTK / 'runtime/frontend_ios.m'),
            str(TOTK / 'ios/Sources/main.m'),
            str(TOTK / 'ios/Sources/touch_pad.m'),
            str(TOTK / 'ios/Sources/advanced_view.m'),
        ]
        for label, defs in (
            ('totk', []),
            ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1']),
            ('tk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1']),
            ('bw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1']),
        ):
            with self.subTest(variant=label):
                cmd = [
                    'xcrun', '--sdk', 'iphoneos', 'clang',
                    '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                    '-fobjc-arc', '-Wall', '-Wextra', '-Werror', '-fsyntax-only',
                    *defs, *inc, *srcs,
                ]
                r = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f'{label} compile failed:\n{r.stderr}')

    @unittest.skipUnless(_has_iphoneos_sdk(), 'requires macOS with iphoneos SDK')
    def test_shell_port_object_compile_and_nm_symbol_isolation(self):
        forbidden = re.compile(
            r'\b_(nvn_fps_lock|nvn_fps_lock_set|front_display_link_hz|front_host_screen_max_hz|runtime_ios_sync_link_hz|front_hdr_headroom|runtime_capture_press|mtl_mfx_interp_set|mtl_present_hz_refresh|OBJC_CLASS_\$_MTLFXFrameInterpolatorDescriptor)\b'
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for game, define in (
                ('acnh', 'GAME_ACNH'),
                ('odyssey', 'GAME_ODYSSEY'),
                ('pla', 'GAME_PLA'),
                ('mk8dx', 'GAME_MK8DX'),
                ('rdr', 'GAME_RDR'),
                ('aocx', 'GAME_AOCX'),
            ):
                with self.subTest(port=game):
                    inc = ['-I', str(TOTK / 'ios/Sources')]
                    for sub in ('runtime', 'third_party/d2r_gfx/gfx/nvn', 'third_party/d2r_gfx/gfx/nvn/include'):
                        p = ROOT / 'games' / game / sub
                        if p.is_dir():
                            inc += ['-I', str(p)]
                    inc += [
                        '-idirafter', str(TOTK / 'runtime'),
                        '-idirafter', str(TOTK / 'third_party/d2r_gfx/gfx/nvn'),
                        '-idirafter', str(TOTK / 'third_party/d2r_gfx/gfx/nvn/include'),
                    ]
                    objs = []
                    for src_name in ('main.m', 'touch_pad.m', 'advanced_view.m'):
                        obj = tmp / f'{game}_{src_name}.o'
                        cmd = [
                            'xcrun', '--sdk', 'iphoneos', 'clang',
                            '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                            '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                            f'-D{define}=1', *inc,
                            '-c', str(TOTK / 'ios/Sources' / src_name), '-o', str(obj),
                        ]
                        r = subprocess.run(cmd, capture_output=True, text=True)
                        self.assertEqual(r.returncode, 0, f'{game} {src_name} failed:\n{r.stderr}')
                        objs.append(str(obj))
                    nm = subprocess.run(['nm', '-u', *objs], capture_output=True, text=True, check=True)
                    hits = forbidden.findall(nm.stdout)
                    self.assertEqual(hits, [], f'{game} referenced forbidden !SHELL_PORT symbols: {hits}')


if __name__ == '__main__':
    unittest.main()
