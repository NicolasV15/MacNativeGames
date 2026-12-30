"""W3-5 Phase 2 integration tests for games/totk/ios/Sources/main.m,
games/totk/ios/Settings.bundle/Root.plist, and games/totk/ios/tools/settings_fr.json.

Verifies all Phase 2 wiring contracts:
1. TOTKQuickDrawerView attaches TOTKDrawerGamepadNav across interactive UIControl rows and calls
   start/stop cleanly on show/dismiss/dealloc without duplicating the drawer.
2. BotW 1.9.0 (#if defined(GAME_BOTW190) && !SHELL_PORT) forwards NSUserDefaults TOTK_BOTW_CHEATS
   with overwrite=0 (preserving devicectl launch env) and exposes 4 live UISwitch rows wired to
   weak runtime_botw190_ios_cheats_* persisted to NSUserDefaults unless env-locked.
3. Data-Only Cheat VM (#if !SHELL_PORT && !defined(GAME_BOTW190)) renders interactive switches for
   allowed data-only cheats and disabled/grayed-out rows with clear Mac-only reasons for
   CHEAT_REFUSED entries when weak runtime_cheats_ready() and runtime_cheats_count() > 0.
4. Users & Mods (#if !SHELL_PORT): wires TOTKStartView/TOTKAdvancedView onManageUsers and a
   drawer button to present TOTKUserProfileViewController; auto-discovers Documents/mods/manifest.tsv
   in didFinishLaunching when TOTK_IOS_MODS default is enabled (default YES) and TOTK_ROMFS_MODS
   is unset, setting TOTK_ROMFS_MODS and TOTK_ROMFS_PROOF_DIR while keeping TOTK_ROMFS_VERIFY=full.
5. Preflight: calls TOTKPreflightCheckSeedPackSpace() before unpacking g_seed_pack and presents
   UIAlertController on insufficient storage instead of unpacking into ENOSPC.
6. Root.plist & settings_fr.json: Zelda-only localized TOTK_MOUSE and TOTK_IOS_MODS rows filtered
   out of all 6 SHELL_PORT panes with zero empty groups and zero CJK leaks in en/fr.
7. Zero SHELL_PORT regressions: iphoneos arm64 -Wall -Wextra -Werror compile + nm -u symbol
   isolation across totk/botw160/botw190/tk2/bw2/dkb and acnh/odyssey/pla/mk8dx/rdr/aocx.
"""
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
IOS_SRC = TOTK / 'ios/Sources'
TOOLS = TOTK / 'ios/tools'
PLIST = TOTK / 'ios/Settings.bundle/Root.plist'
FR_JSON = TOOLS / 'settings_fr.json'

sys.path.insert(0, str(TOOLS))
import build_ipa  # noqa: E402
import settings_strings  # noqa: E402


def _has_sdk(sdk: str) -> bool:
    if sys.platform != 'darwin' or not shutil.which('xcrun'):
        return False
    r = subprocess.run(['xcrun', '--sdk', sdk, '--show-sdk-path'], capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip())


def _extract_method(source: str, signature: str) -> str:
    idx = source.index(signature)
    start = source.index('{', idx)
    depth = 0
    for i in range(start, len(source)):
        ch = source[i]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return source[idx:i + 1]
    raise AssertionError(f'unclosed block for {signature}')


class IosW3MainWiringContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = (IOS_SRC / 'main.m').read_text(encoding='utf-8')

    def test_1_quick_drawer_gamepad_nav_lifecycle_and_no_duplication(self):
        self.assertEqual(self.main.count('@interface TOTKQuickDrawerView : UIView'), 1)
        self.assertEqual(self.main.count('@implementation TOTKQuickDrawerView'), 1)
        self.assertIn('#import "drawer_gamepad_nav.h"', self.main)
        self.assertIn('TOTKDrawerGamepadNav *_gamepadNav;', self.main)
        self.assertIn('[[TOTKDrawerGamepadNav alloc] initWithControls:_navControls onDismiss:', self.main)
        for ctrl in ('_fpsSeg', '_hudSeg', '_touchVisSwitch', '_opacitySlider', '_scaleSlider', '_layoutSeg', 'shotBtn', 'usersBtn'):
            self.assertIn(f'[_navControls addObject:{ctrl}];', self.main)

        did_move = _extract_method(self.main, '- (void)didMoveToWindow {')
        self.assertIn('[self startGamepadNav];', did_move)
        self.assertIn('[self stopGamepadNav];', did_move)

        toggle = _extract_method(self.main, '- (void)toggleQuickSettings {')
        self.assertIn('[drawer stopTimer];', toggle)
        self.assertIn('[drawer startGamepadNav];', toggle)

        self.assertIn('- (void)stopTimer { [_timer invalidate]; _timer = nil; [self stopGamepadNav]; }', self.main)
        self.assertIn('- (void)dealloc { [_timer invalidate]; [_gamepadNav stop]; }', self.main)

    def test_2_botw190_cheats_env_forwarding_and_live_drawer_switches(self):
        self.assertIn('#if defined(GAME_BOTW190) && !SHELL_PORT\n#include "botw190_ios_cheats.h"\n#endif', self.main)
        for fn in (
            'extern int runtime_botw190_ios_cheats_available(void) __attribute__((weak_import));',
            'extern uint32_t runtime_botw190_ios_cheats_supported(void) __attribute__((weak_import));',
            'extern uint32_t runtime_botw190_ios_cheats_mask(void) __attribute__((weak_import));',
            'extern int runtime_botw190_ios_cheat_set(uint32_t bits, int on) __attribute__((weak_import));',
        ):
            self.assertIn(fn, self.main)

        # Env lock recorded in didFinishLaunching before apply_settings()
        launch = _extract_method(self.main, '- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)options {')
        self.assertIn('g_botw190_cheats_env_locked = getenv("TOTK_BOTW_CHEATS") != NULL;', launch)
        self.assertLess(
            launch.index('g_botw190_cheats_env_locked = getenv("TOTK_BOTW_CHEATS") != NULL;'),
            launch.index('apply_settings();'),
        )

        # Forwarded in startGame with overwrite=0 (after start/advanced screen so Advanced isn't falsely env-locked)
        start_game = _extract_method(self.main, '- (void)startGame {')
        self.assertIn('setenv("TOTK_BOTW_CHEATS", savedCheats.UTF8String, 0);', start_game)

        # 4 live switches wired in drawer and persisted unless env-locked
        for bit in (
            'BOTW190_IOS_CHEAT_DURABILITY',
            'BOTW190_IOS_CHEAT_INVINCIBLE',
            'BOTW190_IOS_CHEAT_STAMINA',
            'BOTW190_IOS_CHEAT_ARROWS',
        ):
            self.assertIn(bit, self.main)
        handler = _extract_method(self.main, '- (void)botw190CheatChanged:(UISwitch *)sender {')
        self.assertIn('runtime_botw190_ios_cheat_set(bit, sender.isOn ? 1 : 0);', handler)
        self.assertIn('if (!g_botw190_cheats_env_locked)', handler)
        self.assertIn('forKey:@"TOTK_BOTW_CHEATS"', handler)

    def test_3_data_only_cheat_vm_drawer_rows_and_refused_styling(self):
        for fn in (
            'extern int runtime_cheats_ready(void) __attribute__((weak_import));',
            'extern int runtime_cheats_count(void) __attribute__((weak_import));',
            'extern const char *runtime_cheats_name(int i) __attribute__((weak_import));',
            'extern const char *runtime_cheats_name_zh(int i) __attribute__((weak_import));',
            'extern int runtime_cheats_state(int i) __attribute__((weak_import));',
            'extern void runtime_cheats_problem(int i, char *out, size_t n) __attribute__((weak_import));',
            'extern int runtime_cheats_set(int i, int on) __attribute__((weak_import));',
        ):
            self.assertIn(fn, self.main)

        drawer_init = _extract_method(self.main, '- (instancetype)initWithFrame:(CGRect)frame hostView:(UIView *)hostView {')
        self.assertIn('&runtime_cheats_ready != NULL && runtime_cheats_ready()', drawer_init)
        self.assertIn('&runtime_cheats_count != NULL && runtime_cheats_count() > 0', drawer_init)
        self.assertIn('BOOL refused = (st & TOTK_CHEAT_REFUSED) != 0;', drawer_init)
        self.assertIn('sw.enabled = !refused && !master;', drawer_init)
        self.assertIn('if (refused) row.alpha = 0.58;', drawer_init)
        self.assertIn('vmCheatReasonForIndex:i state:st', drawer_init)

        reason_fn = _extract_method(self.main, '- (NSString *)vmCheatReasonForIndex:(int)index state:(int)st {')
        self.assertIn('runtime_cheats_problem(index, why, sizeof why);', reason_fn)
        self.assertIn('Mac-only', reason_fn)
        self.assertIn('仅 Mac 支持', reason_fn)

        vm_handler = _extract_method(self.main, '- (void)vmCheatChanged:(UISwitch *)sender {')
        self.assertIn('runtime_cheats_set((int)sender.tag, sender.isOn ? 1 : 0);', vm_handler)

    def test_4_users_view_controller_and_mods_auto_discovery(self):
        self.assertIn('#import "user_profile_view.h"', self.main)
        self.assertIn('@interface TOTKUserProfileViewController : UIViewController', self.main)
        self.assertIn('[[TOTKUserProfileView alloc] initWithFrame:CGRectZero onBack:', self.main)

        present_fn = _extract_method(self.main, '- (void)presentUserProfiles {')
        self.assertIn('[TOTKUserProfileViewController new]', present_fn)
        self.assertIn('[self presentViewController:vc animated:YES completion:nil];', present_fn)

        prep = _extract_method(self.main, '- (void)prepareAndStart {')
        self.assertIn('startView.onManageUsers = ^{ [weak presentUserProfiles]; };', prep)

        toggle = _extract_method(self.main, '- (void)toggleQuickSettings {')
        self.assertIn('drawer.onManageUsers = ^{', toggle)
        self.assertIn('[strongSelf presentUserProfiles];', toggle)

        launch = _extract_method(self.main, '- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)options {')
        self.assertIn('if (!getenv("TOTK_ROMFS_MODS"))', launch)
        self.assertIn('objectForKey:@"TOTK_IOS_MODS"', launch)
        self.assertIn('stringByAppendingPathComponent:@"mods"', launch)
        self.assertIn('stringByAppendingPathComponent:@"manifest.tsv"', launch)
        self.assertIn('setenv("TOTK_ROMFS_MODS", modsDir.fileSystemRepresentation, 0);', launch)
        self.assertIn('setenv("TOTK_ROMFS_PROOF_DIR", docs.fileSystemRepresentation, 0);', launch)
        # Never overrides or clears TOTK_ROMFS_VERIFY=full
        self.assertNotIn('setenv("TOTK_ROMFS_VERIFY"', self.main)
        self.assertNotIn('unsetenv("TOTK_ROMFS_VERIFY"', self.main)

    def test_5_preflight_seed_pack_space_check_before_unpack(self):
        self.assertIn('#import "preflight_check.h"', self.main)
        boot = _extract_method(self.main, '- (void)boot {')
        self.assertIn('TOTKPreflightCheckSeedPackSpace(g_seed_pack, destParent, &spaceWarn, &spaceRes)', boot)
        self.assertIn('UIAlertController alertControllerWithTitle:title', boot)
        self.assertLess(
            boot.index('TOTKPreflightCheckSeedPackSpace('),
            boot.index('seed_unpack(pack, to,'),
        )
        # Ensure g_seed_pack is not cleared before space check passes (allowing Retry)
        self.assertLess(
            boot.index('TOTKPreflightCheckSeedPackSpace('),
            boot.index('g_seed_pack = nil;'),
        )

    def test_6_settings_bundle_mouse_and_mods_zelda_only_and_localized(self):
        root = plistlib.loads(PLIST.read_bytes())
        rows = {s['Key']: s for s in root['PreferenceSpecifiers'] if s.get('Key')}
        self.assertIn('TOTK_MOUSE', rows)
        self.assertIn('TOTK_IOS_MODS', rows)
        self.assertEqual(rows['TOTK_MOUSE']['Type'], 'PSToggleSwitchSpecifier')
        self.assertIs(rows['TOTK_MOUSE']['DefaultValue'], False)
        self.assertEqual(rows['TOTK_MOUSE'].get('TOTKApp'), 'zelda_hdr')

        self.assertEqual(rows['TOTK_IOS_MODS']['Type'], 'PSToggleSwitchSpecifier')
        self.assertIs(rows['TOTK_IOS_MODS']['DefaultValue'], True)
        self.assertEqual(rows['TOTK_IOS_MODS'].get('TOTKApp'), 'zelda_hdr')

        # French localization & CJK-free en/fr strings
        fr = json.loads(FR_JSON.read_text(encoding='utf-8'))
        tables = settings_strings.tables(root, fr)
        for key in ('TOTK_MOUSE', 'TOTK_IOS_MODS'):
            row = rows[key]
            for field in ('Title', 'FooterText'):
                txt = row.get(field)
                if not txt:
                    continue
                self.assertIn(txt, tables['en'], f'{key}.{field} missing English')
                en = tables['en'][txt]
                self.assertIn(en, fr, f'{key}.{field} missing French for {en!r}')
                for lang in ('en', 'fr'):
                    self.assertNotRegex(tables[lang][txt], settings_strings.CJK)

        # Native Zelda panes keep TOTK_MOUSE & TOTK_IOS_MODS; all 6 SHELL_PORT + NS2 panes drop them cleanly
        for app in ('totk', 'botw'):
            pane = build_ipa.pane_for(plistlib.loads(PLIST.read_bytes()), app)
            keys = {s.get('Key') for s in pane['PreferenceSpecifiers'] if s.get('Key')}
            self.assertIn('TOTK_MOUSE', keys, app)
            self.assertIn('TOTK_IOS_MODS', keys, app)

        for app in ('acnh', 'odyssey', 'pla', 'mk8dx', 'rdr', 'aocx', 'ns2'):
            raw = plistlib.loads(PLIST.read_bytes())
            pane = build_ipa.bananza_pane(raw) if app == 'ns2' else build_ipa.pane_for(raw, app)
            specs = pane['PreferenceSpecifiers']
            keys = {s.get('Key') for s in specs if s.get('Key')}
            self.assertNotIn('TOTK_MOUSE', keys, f'{app} leaked TOTK_MOUSE')
            self.assertNotIn('TOTK_IOS_MODS', keys, f'{app} leaked TOTK_IOS_MODS')
            self.assertFalse(any('Mods' in (s.get('Title') or '') for s in specs if s.get('Type') == 'PSGroupSpecifier'),
                             f'{app} leaked Mods group')
            for i, spec in enumerate(specs):
                if spec.get('Type') == 'PSGroupSpecifier':
                    self.assertLess(i + 1, len(specs), f'{app} trailing empty group')
                    self.assertNotEqual(specs[i + 1].get('Type'), 'PSGroupSpecifier', f'{app} empty group')


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'requires macOS Xcode clang')
class IosW3BehavioralProbeTests(unittest.TestCase):
    def test_mods_autodiscovery_and_botw190_forwarding_behavior(self):
        main_src = (IOS_SRC / 'main.m').read_text(encoding='utf-8')
        fmt_fn = _extract_method(main_src, 'static NSString *botw190_cheats_format(uint32_t mask) {')

        probe = f'''
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "botw190_ios_cheats.h"

{fmt_fn}

static void run_mods_discovery(NSString *docs, id iosModsSaved) {{
    NSFileManager *fm = NSFileManager.defaultManager;
    if (!getenv("TOTK_ROMFS_MODS")) {{
        const char *iosModsEnv = getenv("TOTK_IOS_MODS");
        BOOL modsEnabled = (iosModsEnv && *iosModsEnv)
            ? (strcmp(iosModsEnv, "0") != 0)
            : (iosModsSaved ? [iosModsSaved boolValue] : YES);
        if (modsEnabled) {{
            NSString *modsDir = [docs stringByAppendingPathComponent:@"mods"];
            NSString *modsManifest = [modsDir stringByAppendingPathComponent:@"manifest.tsv"];
            BOOL manifestIsDir = NO;
            if ([fm fileExistsAtPath:modsManifest isDirectory:&manifestIsDir] && !manifestIsDir) {{
                setenv("TOTK_ROMFS_MODS", modsDir.fileSystemRepresentation, 0);
                setenv("TOTK_ROMFS_PROOF_DIR", docs.fileSystemRepresentation, 0);
            }}
        }}
    }}
}}

int main(int argc, char **argv) {{
    assert(argc == 2);
    @autoreleasepool {{
        NSString *docs = @(argv[1]);
        NSString *modsDir = [docs stringByAppendingPathComponent:@"mods"];
        NSString *manifest = [modsDir stringByAppendingPathComponent:@"manifest.tsv"];
        NSFileManager *fm = NSFileManager.defaultManager;

        /* 1. Missing manifest.tsv -> TOTK_ROMFS_MODS stays unset. */
        unsetenv("TOTK_ROMFS_MODS");
        unsetenv("TOTK_ROMFS_PROOF_DIR");
        unsetenv("TOTK_IOS_MODS");
        setenv("TOTK_ROMFS_VERIFY", "full", 1);
        run_mods_discovery(docs, nil);
        assert(getenv("TOTK_ROMFS_MODS") == NULL);
        assert(!strcmp(getenv("TOTK_ROMFS_VERIFY"), "full"));

        /* 2. Directory named manifest.tsv is ignored. */
        assert([fm createDirectoryAtPath:manifest withIntermediateDirectories:YES attributes:nil error:nil]);
        run_mods_discovery(docs, nil);
        assert(getenv("TOTK_ROMFS_MODS") == NULL);
        assert([fm removeItemAtPath:manifest error:nil]);

        /* 3. Regular manifest.tsv + default enabled (nil) -> auto-discovers mods & proof dir, keeps VERIFY=full. */
        assert([@"# path\\tsize\\tsha256\\toriginal_sha256\\n" writeToFile:manifest atomically:YES encoding:NSUTF8StringEncoding error:nil]);
        run_mods_discovery(docs, nil);
        assert(getenv("TOTK_ROMFS_MODS") != NULL && !strcmp(getenv("TOTK_ROMFS_MODS"), modsDir.fileSystemRepresentation));
        assert(getenv("TOTK_ROMFS_PROOF_DIR") != NULL && !strcmp(getenv("TOTK_ROMFS_PROOF_DIR"), docs.fileSystemRepresentation));
        assert(!strcmp(getenv("TOTK_ROMFS_VERIFY"), "full"));

        /* 4. TOTK_IOS_MODS saved NO -> disabled. */
        unsetenv("TOTK_ROMFS_MODS");
        unsetenv("TOTK_ROMFS_PROOF_DIR");
        run_mods_discovery(docs, @NO);
        assert(getenv("TOTK_ROMFS_MODS") == NULL);

        /* 5. TOTK_IOS_MODS=0 env overrides saved YES -> disabled. */
        setenv("TOTK_IOS_MODS", "0", 1);
        run_mods_discovery(docs, @YES);
        assert(getenv("TOTK_ROMFS_MODS") == NULL);
        unsetenv("TOTK_IOS_MODS");

        /* 6. Explicit TOTK_ROMFS_MODS=0 or custom path is preserved. */
        setenv("TOTK_ROMFS_MODS", "0", 1);
        run_mods_discovery(docs, @YES);
        assert(!strcmp(getenv("TOTK_ROMFS_MODS"), "0"));
        setenv("TOTK_ROMFS_MODS", "/custom/mods", 1);
        run_mods_discovery(docs, @YES);
        assert(!strcmp(getenv("TOTK_ROMFS_MODS"), "/custom/mods"));

        /* 7. BotW 1.9.0 forwarding with overwrite=0 preserves devicectl env. */
        setenv("TOTK_BOTW_CHEATS", "invincible", 1);
        NSString *saved = botw190_cheats_format(BOTW190_IOS_CHEAT_DURABILITY | BOTW190_IOS_CHEAT_ARROWS);
        assert([saved isEqualToString:@"durability,arrows"]);
        setenv("TOTK_BOTW_CHEATS", saved.UTF8String, 0);
        assert(!strcmp(getenv("TOTK_BOTW_CHEATS"), "invincible"));

        unsetenv("TOTK_BOTW_CHEATS");
        setenv("TOTK_BOTW_CHEATS", saved.UTF8String, 0);
        assert(!strcmp(getenv("TOTK_BOTW_CHEATS"), "durability,arrows"));

        puts("PASS_W3_BEHAVIOR");
    }}
    return 0;
}}
'''
        with tempfile.TemporaryDirectory(prefix='ios-w3-behavior-') as td:
            root = Path(td)
            docs = root / 'Documents'
            docs.mkdir()
            src = root / 'probe.m'
            exe = root / 'probe'
            src.write_text(probe, encoding='utf-8')
            build = subprocess.run(
                ['xcrun', 'clang', '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                 '-I', str(TOTK / 'runtime'), '-framework', 'Foundation',
                 str(src), '-o', str(exe)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe), str(docs)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), 'PASS_W3_BEHAVIOR')


@unittest.skipUnless(_has_sdk('iphoneos'), 'requires macOS with iphoneos SDK')
class IosW3CompileAndSymbolIsolationTests(unittest.TestCase):
    def test_main_m_all_six_native_and_six_shell_port_targets_werror_and_nm(self):
        native_targets = (
            ('totk', []),
            ('botw160', ['-DGAME_BOTW=1', '-DGAME_BOTW160=1']),
            ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1']),
            ('tk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1']),
            ('bw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1']),
            ('dkb', ['-DGAME_DKB=1', '-DGAME_NS2=1']),
        )
        shell_ports = (
            ('acnh', 'GAME_ACNH'),
            ('odyssey', 'GAME_ODYSSEY'),
            ('pla', 'GAME_PLA'),
            ('mk8dx', 'GAME_MK8DX'),
            ('rdr', 'GAME_RDR'),
            ('aocx', 'GAME_AOCX'),
        )
        forbidden_port = re.compile(
            r'\b_(nvn_fps_lock|nvn_fps_lock_set|front_display_link_hz|front_host_screen_max_hz|'
            r'runtime_ios_sync_link_hz|front_hdr_headroom|runtime_capture_press|'
            r'mtl_mfx_interp_set|mtl_present_hz_refresh|'
            r'OBJC_CLASS_\$_MTLFXFrameInterpolatorDescriptor|'
            r'OBJC_CLASS_\$_TOTKUserProfileView|'
            r'OBJC_CLASS_\$_TOTKUserProfileViewController|'
            r'runtime_users_\w*|runtime_cheats_\w*|runtime_botw190_ios_cheat\w*|'
            r'runtime_mouse_\w*)\b'
        )

        inc_native = [
            '-I', str(TOTK / 'runtime'),
            '-I', str(IOS_SRC),
            '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn'),
            '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn/include'),
        ]

        with tempfile.TemporaryDirectory(prefix='ios-w3-targets-') as td:
            tmp = Path(td)
            for label, defs in native_targets:
                with self.subTest(target=label):
                    obj = tmp / f'main_{label}.o'
                    cmd = [
                        'xcrun', '--sdk', 'iphoneos', 'clang',
                        '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                        '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                        *defs, *inc_native, '-c', str(IOS_SRC / 'main.m'), '-o', str(obj),
                    ]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, f'{label} main.m failed:\n{r.stderr}')
                    nm_u = subprocess.check_output(['nm', '-u', str(obj)], text=True)
                    nm_m = subprocess.check_output(['nm', '-m', str(obj)], text=True)
                    self.assertIn('_OBJC_CLASS_$_TOTKDrawerGamepadNav', nm_u)
                    self.assertIn('_TOTKPreflightCheckSeedPackSpace', nm_u)
                    self.assertIn('_OBJC_CLASS_$_TOTKUserProfileView', nm_u)
                    if label == 'botw190':
                        self.assertIn('weak external _runtime_botw190_ios_cheats_available', nm_m)
                        self.assertNotIn('_runtime_cheats_ready', nm_u)
                    else:
                        self.assertIn('weak external _runtime_cheats_ready', nm_m)
                        self.assertNotIn('_runtime_botw190_ios_cheats_available', nm_u)
                    if label == 'dkb':
                        self.assertNotIn('_runtime_mouse_set', nm_u)
                    else:
                        self.assertIn('_runtime_mouse_set', nm_u)

            for game, define in shell_ports:
                with self.subTest(port=game):
                    inc = ['-I', str(IOS_SRC)]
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
                    for src_name in ('main.m', 'drawer_gamepad_nav.m', 'preflight_check.m'):
                        obj = tmp / f'{game}_{src_name}.o'
                        cmd = [
                            'xcrun', '--sdk', 'iphoneos', 'clang',
                            '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                            '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                            f'-D{define}=1', *inc, '-c', str(IOS_SRC / src_name), '-o', str(obj),
                        ]
                        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                        self.assertEqual(r.returncode, 0, f'{game} {src_name} failed:\n{r.stderr}')
                        objs.append(str(obj))
                    nm_u = subprocess.check_output(['nm', '-u', *objs], text=True)
                    hits = forbidden_port.findall(nm_u)
                    self.assertEqual(hits, [], f'{game} leaked forbidden !SHELL_PORT symbols: {hits}')
                    main_nm = subprocess.check_output(['nm', '-u', objs[0]], text=True)
                    self.assertIn('_OBJC_CLASS_$_TOTKDrawerGamepadNav', main_nm)
                    self.assertIn('_TOTKPreflightCheckSeedPackSpace', main_nm)


if __name__ == '__main__':
    unittest.main()
