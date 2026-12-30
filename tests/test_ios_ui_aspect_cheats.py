"""Verification for iOS start_screen / advanced_view W3-4 updates:
1. BotW aspect ratio toggle unlocked under #if !SHELL_PORT in advanced_view.m.
2. BotW 1.9.0 (#if defined(GAME_BOTW190) && !SHELL_PORT) 4 RX-safe built-in cheats
   (durability, invincible, stamina, arrows) persisted to NSUserDefaults TOTK_BOTW_CHEATS
   with canonical comma-separated tokens, honoring external launch env TOTK_BOTW_CHEATS
   override without clobbering it.
3. Gentle non-blocking 4GB RAM warning banner when physicalMemory <= 4800 MiB and heavy
   preset (1080p / 1600+TAA / NS2 2K) is picked, on both start_screen and advanced_view.
4. Optional onManageUsers callback button hook (!SHELL_PORT) on TOTKStartView and
   TOTKAdvancedView without breaking existing init signatures or GAME_OOT.
5. Zero regressions across totk/botw160/botw190/tk2/bw2 and SHELL_PORT (acnh/odyssey/
   pla/mk8dx/rdr/aocx) with iphoneos arm64 -Wall -Wextra -Werror + nm -u isolation.
"""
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


def _has_iphoneos_sdk() -> bool:
    if sys.platform != 'darwin' or not shutil.which('xcrun'):
        return False
    r = subprocess.run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'],
                       capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip())


def _extract_fn(source: str, sig: str) -> str:
    idx = source.index(sig)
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
    raise AssertionError(f'unclosed function {sig}')


class IosUiAspectCheatsStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adv_h = (IOS_SRC / 'advanced_view.h').read_text(encoding='utf-8')
        cls.adv_m = (IOS_SRC / 'advanced_view.m').read_text(encoding='utf-8')
        cls.start_h = (IOS_SRC / 'start_screen.h').read_text(encoding='utf-8')
        cls.start_m = (IOS_SRC / 'start_screen.m').read_text(encoding='utf-8')

    def test_botw_aspect_ratio_unlocked_for_all_non_shell_ports(self):
        idx = self.adv_m.index('_aspect = [self segments:')
        guard = self.adv_m[self.adv_m.rindex('#if', 0, idx):idx]
        self.assertTrue(guard.startswith('#if !SHELL_PORT'), f'unexpected guard: {guard!r}')
        self.assertNotIn('!defined(GAME_BOTW)', guard)
        # Ensure picture_profile still maps BotW aspect_169 -> TOTK_ASPECT=0
        pp = (IOS_SRC / 'picture_profile.c').read_text(encoding='utf-8')
        self.assertIn('g == PP_GAME_BOTW', pp)

    def test_botw190_four_rx_safe_cheats_and_env_override(self):
        self.assertIn('#if defined(GAME_BOTW190) && !SHELL_PORT\n#include "botw190_ios_cheats.h"\n#endif', self.adv_m)
        for ivar in ('_cheatDurability', '_cheatInvincible', '_cheatStamina', '_cheatArrows'):
            self.assertIn(ivar, self.adv_m)
        for tok in ('@"durability"', '@"invincible"', '@"stamina"', '@"arrows"'):
            self.assertIn(tok, self.adv_m)
        for label in ('Equipment durability', 'Invincible incl. cold water', 'Infinite stamina', 'Infinite arrows'):
            self.assertIn(label, self.adv_m)

        # Persisted to NSUserDefaults TOTK_BOTW_CHEATS; never mutates picture profile or launch env
        cheat_fn = _extract_fn(self.adv_m, '- (void)cheatChanged {')
        self.assertIn('if (_cheatEnvOverride)', cheat_fn)
        self.assertIn('forKey:@"TOTK_BOTW_CHEATS"', cheat_fn)
        self.assertNotIn('[self changed]', cheat_fn)
        self.assertNotIn('setenv(', cheat_fn)
        self.assertNotIn('unsetenv(', cheat_fn)

        # Checks launch env without clobbering it
        self.assertIn('const char *cheatEnv = getenv("TOTK_BOTW_CHEATS");', self.adv_m)
        self.assertIn('sw.enabled = !_cheatEnvOverride;', self.adv_m)
        self.assertIn('overridden by launch env TOTK_BOTW_CHEATS', self.adv_m)

        # Gamepad step:by: respects enabled and handles all 4 cheat switches
        step_fn = _extract_fn(self.adv_m, '- (void)step:(UIView *)at by:(int)d {')
        self.assertIn('if (!s.enabled) return;', step_fn)
        self.assertIn('_cheatDurability', step_fn)
        self.assertIn('_cheatArrows', step_fn)

    def test_4gb_ram_warning_banner_is_non_blocking_on_both_views(self):
        for name, src in (('advanced_view.m', self.adv_m), ('start_screen.m', self.start_m)):
            with self.subTest(file=name):
                self.assertIn('4800ULL << 20', src)
                self.assertIn('NSProcessInfo.processInfo.physicalMemory', src)
                self.assertIn('_ramWarningBanner.hidden = !warn;', src)
                self.assertIn('box.hidden = YES;', src)
                # Banner must never be added to controller focus controls or disable Play
                self.assertNotIn('[controls addObject:_ramWarningBanner]', src)
                self.assertNotIn('_start.enabled = NO', src)
                self.assertNotIn('_play.enabled = NO', src)

        show_adv = _extract_fn(self.adv_m, '- (void)show {')
        self.assertIn('[self updateRamWarning];', show_adv)
        show_prof = _extract_fn(self.start_m, '- (void)showProfile {')
        self.assertLess(show_prof.index('[self updateRamWarning];'), show_prof.index('#if SHELL_PORT'))
        changed_start = _extract_fn(self.start_m, '- (void)changed {')
        self.assertIn('[self updateRamWarning];', changed_start)

    def test_optional_on_manage_users_hook_preserves_existing_inits_and_oot(self):
        # Existing init signatures preserved verbatim
        self.assertIn('- (instancetype)initWithFrame:(CGRect)frame onBack:(void (^)(void))onBack onStart:(void (^)(void))onStart;',
                      self.adv_h)
        self.assertIn('- (instancetype)initWithFrame:(CGRect)frame onStart:(void (^)(void))onStart;',
                      self.start_h)

        # New hook strictly gated by !SHELL_PORT
        for name, hdr in (('advanced_view.h', self.adv_h), ('start_screen.h', self.start_h)):
            with self.subTest(header=name):
                self.assertIn('#if !SHELL_PORT', hdr)
                self.assertIn('@property (nonatomic, copy) void (^onManageUsers)(void);', hdr)
                self.assertIn('onManageUsers:(void (^)(void))onManageUsers;', hdr)

        # GAME_OOT branch of start_screen.h does not include port_features.h (oot has none)
        oot_branch = self.start_h[:self.start_h.index('#else')]
        self.assertNotIn('port_features.h', oot_branch)
        self.assertNotIn('onManageUsers', oot_branch)

        # Hidden when nil, forwarded from start_screen to advanced_view, and reachable by controller
        self.assertIn('_manageUsers.hidden = (_onManageUsers == nil);', self.start_m)
        self.assertIn('_manageUsers.hidden = (_onManageUsers == nil);', self.adv_m)
        open_adv = _extract_fn(self.start_m, '- (void)openAdvanced {')
        self.assertIn('onManageUsers:_onManageUsers', open_adv)
        set_mu = _extract_fn(self.start_m, '- (void)setOnManageUsers:(void (^)(void))onManageUsers {')
        self.assertIn('_advancedView.onManageUsers = _onManageUsers;', set_mu)


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'),
                     'native macOS ObjC behavioral probes require Xcode clang')
class IosUiAspectCheatsBehaviorTests(unittest.TestCase):
    def test_botw190_cheats_format_and_env_override_probe(self):
        adv_m = (IOS_SRC / 'advanced_view.m').read_text(encoding='utf-8')
        fmt_fn = _extract_fn(adv_m, 'static NSString *botw190_cheats_format(uint32_t mask) {')
        res_fn = _extract_fn(adv_m, 'static uint32_t botw190_cheats_resolve(const char *env_val, const char *defaults_val, BOOL *env_override, BOOL *env_bad) {')

        probe = f'''
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdio.h>
#include "botw190_ios_cheats.h"

{fmt_fn}

{res_fn}

int main(void) {{
    @autoreleasepool {{
        /* 1. All 16 masks round-trip cleanly via canonical comma-separated tokens. */
        assert([botw190_cheats_format(0x0u) isEqualToString:@""]);
        assert([botw190_cheats_format(0x1u) isEqualToString:@"durability"]);
        assert([botw190_cheats_format(0x2u) isEqualToString:@"invincible"]);
        assert([botw190_cheats_format(0x4u) isEqualToString:@"stamina"]);
        assert([botw190_cheats_format(0x8u) isEqualToString:@"arrows"]);
        assert([botw190_cheats_format(0x9u) isEqualToString:@"durability,arrows"]);
        assert([botw190_cheats_format(0xfu) isEqualToString:@"durability,invincible,stamina,arrows"]);

        for (uint32_t m = 0; m <= BOTW190_IOS_CHEAT_ALL; m++) {{
            NSString *s = botw190_cheats_format(m);
            uint32_t parsed = 0xdeadbeefu;
            int bad = -1;
            botw190_ios_cheats_parse_env(s.UTF8String, &parsed, &bad);
            assert(bad == 0 && parsed == m);
            assert(s.length < 64);
        }}

        /* 2. Defaults-only resolution (no external launch env). */
        BOOL ov = YES, bad = YES;
        assert(botw190_cheats_resolve(NULL, NULL, &ov, &bad) == 0u && !ov && !bad);
        assert(botw190_cheats_resolve(NULL, "durability,stamina", &ov, &bad) == 0x5u && !ov && !bad);
        assert(botw190_cheats_resolve(NULL, "bogus", &ov, &bad) == 0u && !ov && !bad);

        /* 3. External launch env override takes precedence without clobbering defaults. */
        assert(botw190_cheats_resolve("invincible,arrows", "durability", &ov, &bad) == 0xau && ov && !bad);
        assert(botw190_cheats_resolve("all", NULL, &ov, &bad) == 0xfu && ov && !bad);
        assert(botw190_cheats_resolve("", "all", &ov, &bad) == 0u && ov && !bad);
        assert(botw190_cheats_resolve("0", "all", &ov, &bad) == 0u && ov && !bad);
        assert(botw190_cheats_resolve("off", "durability,arrows", &ov, &bad) == 0u && ov && !bad);
        assert(botw190_cheats_resolve("bogus", "all", &ov, &bad) == 0u && ov && bad);

        printf("PASS_CHEATS\\n");
    }}
    return 0;
}}
'''
        with tempfile.TemporaryDirectory(prefix='ios-cheats-probe-') as tmp:
            src = Path(tmp) / 'probe.m'
            exe = Path(tmp) / 'probe'
            src.write_text(probe, encoding='utf-8')
            build = subprocess.run(
                ['xcrun', 'clang', '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                 '-I', str(TOTK / 'runtime'), '-framework', 'Foundation',
                 str(src), '-o', str(exe)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), 'PASS_CHEATS')

    def test_4gb_ram_warning_thresholds_and_presets_probe(self):
        adv_m = (IOS_SRC / 'advanced_view.m').read_text(encoding='utf-8')
        start_m = (IOS_SRC / 'start_screen.m').read_text(encoding='utf-8')
        adv_low = _extract_fn(adv_m, 'static BOOL adv_is_low_ram_bytes(uint64_t bytes) {')
        adv_heavy = _extract_fn(adv_m, 'static BOOL adv_is_heavy_picture(const pp_picture *p, pp_game g) {')
        st_low = _extract_fn(start_m, 'static BOOL start_is_low_ram_bytes(uint64_t bytes) {')
        st_heavy = _extract_fn(start_m, 'static BOOL start_is_heavy_picture(const pp_picture *p, pp_game g) {')

        probe = f'''
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdio.h>
#include "picture_profile.h"

static const uint64_t kLowRamWarnMaxBytes = 4800ULL << 20;
{adv_low}
{adv_heavy}
{st_low}
{st_heavy}

static void check_heavy(const pp_picture *p, pp_game g, BOOL want) {{
    assert(adv_is_heavy_picture(p, g) == want);
    assert(start_is_heavy_picture(p, g) == want);
}}

int main(void) {{
    /* 1. RAM threshold boundaries (<= 4800 MiB). */
    assert(!adv_is_low_ram_bytes(0));
    assert(!start_is_low_ram_bytes(0));
    assert(adv_is_low_ram_bytes(3800ULL << 20));
    assert(start_is_low_ram_bytes(4096ULL << 20));
    assert(adv_is_low_ram_bytes(4800ULL << 20));
    assert(start_is_low_ram_bytes(4800ULL << 20));
    assert(!adv_is_low_ram_bytes((4800ULL << 20) + 1ULL));
    assert(!start_is_low_ram_bytes(6144ULL << 20));
    assert(!adv_is_low_ram_bytes(8192ULL << 20));

    /* 2. Built-in profiles across TotK, BotW, TK2, BW2. */
    const pp_game games[] = {{PP_GAME_TOTK, PP_GAME_BOTW, PP_GAME_TK2, PP_GAME_BW2}};
    for (size_t i = 0; i < sizeof games / sizeof *games; i++) {{
        pp_picture q, perf, eco;
        assert(pp_profile_picture_for(PP_QUALITY, games[i], &q));
        assert(pp_profile_picture_for(PP_PERFORMANCE, games[i], &perf));
        assert(pp_profile_picture_for(PP_ECONOMY, games[i], &eco));
        check_heavy(&q, games[i], YES);
        check_heavy(&perf, games[i], NO);
        check_heavy(&eco, games[i], NO);
    }}

    /* 3. Custom combinations: 1080p docked, 1600+TAA, NS2 2K, light handheld. */
    pp_picture hh_1600_taa = {{PP_HANDHELD, 1600, 1, 30, 0, 0, 0}};
    pp_picture hh_1600_no_taa = {{PP_HANDHELD, 1600, 0, 60, 0, 0, 0}};
    pp_picture hh_720_taa = {{PP_HANDHELD, 1280, 1, 30, 0, 0, 0}};
    pp_picture docked_1080 = {{PP_DOCKED, 1920, 0, 30, 0, 0, 0}};
    pp_picture ns2_2k = {{PP_DOCKED, 2560, 0, 60, 0, 0, 0}};
    pp_picture ns2_hh_1080 = {{PP_HANDHELD, 1920, 0, 60, 0, 0, 0}};
    pp_picture ns2_hh_720 = {{PP_HANDHELD, 1280, 0, 60, 0, 0, 0}};

    check_heavy(&hh_1600_taa, PP_GAME_TOTK, YES);
    check_heavy(&hh_1600_no_taa, PP_GAME_TOTK, NO);
    check_heavy(&hh_720_taa, PP_GAME_TOTK, NO);
    check_heavy(&hh_720_taa, PP_GAME_BOTW, NO);
    check_heavy(&docked_1080, PP_GAME_BOTW, YES);
    check_heavy(&ns2_2k, PP_GAME_TK2, YES);
    check_heavy(&ns2_2k, PP_GAME_BW2, YES);
    check_heavy(&ns2_hh_1080, PP_GAME_TK2, YES);
    check_heavy(&ns2_hh_720, PP_GAME_TK2, NO);

    printf("PASS_RAM\\n");
    return 0;
}}
'''
        with tempfile.TemporaryDirectory(prefix='ios-ram-probe-') as tmp:
            src = Path(tmp) / 'probe.m'
            exe = Path(tmp) / 'probe'
            src.write_text(probe, encoding='utf-8')
            build = subprocess.run(
                ['xcrun', 'clang', '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                 '-I', str(IOS_SRC), '-framework', 'Foundation',
                 str(src), str(IOS_SRC / 'picture_profile.c'), '-o', str(exe)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), 'PASS_RAM')


class IosUiAspectCheatsIphoneOsCompileTests(unittest.TestCase):
    @unittest.skipUnless(_has_iphoneos_sdk(), 'requires macOS with iphoneos SDK')
    def test_arm64_werror_syntax_across_zelda_and_oot_variants(self):
        inc = [
            '-I', str(TOTK / 'runtime'),
            '-I', str(IOS_SRC),
            '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn'),
            '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn/include'),
        ]
        srcs = [str(IOS_SRC / 'advanced_view.m'), str(IOS_SRC / 'start_screen.m')]
        for label, defs in (
            ('totk', []),
            ('botw160', ['-DGAME_BOTW=1', '-DGAME_BOTW160=1']),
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
                self.assertEqual(r.returncode, 0, f'{label} failed:\n{r.stderr}')

        # Verify games/oot/ios/Sources/start_screen.m (symlinks start_screen.h) still builds cleanly
        oot_ios = ROOT / 'games/oot/ios/Sources'
        oot_cmd = [
            'xcrun', '--sdk', 'iphoneos', 'clang',
            '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
            '-fobjc-arc', '-Wall', '-Wextra', '-Werror', '-fsyntax-only',
            '-DGAME_OOT=1',
            '-I', str(oot_ios),
            '-I', str(ROOT / 'games/oot/runtime'),
            '-I', str(ROOT / 'shared/runtime'),
            '-I', str(ROOT / 'shared/third_party/d2r_gfx/gfx/nvn'),
            '-I', str(ROOT / 'shared/third_party/d2r_gfx/gfx/nvn/include'),
            str(oot_ios / 'start_screen.m'),
        ]
        r = subprocess.run(oot_cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f'oot start_screen.m failed:\n{r.stderr}')

    @unittest.skipUnless(_has_iphoneos_sdk(), 'requires macOS with iphoneos SDK')
    def test_shell_port_object_compile_and_nm_isolation(self):
        forbidden = re.compile(
            r'\b_(nvn_fps_lock|nvn_fps_lock_set|front_display_link_hz|front_host_screen_max_hz|'
            r'runtime_ios_sync_link_hz|front_hdr_headroom|runtime_capture_press|'
            r'mtl_mfx_interp_set|mtl_present_hz_refresh|'
            r'OBJC_CLASS_\$_MTLFXFrameInterpolatorDescriptor|'
            r'runtime_botw190_ios_cheat\w*)\b'
        )
        with tempfile.TemporaryDirectory(prefix='ios-ui-ports-') as td:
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
                    for src_name in ('advanced_view.m', 'start_screen.m'):
                        obj = tmp / f'{game}_{src_name}.o'
                        cmd = [
                            'xcrun', '--sdk', 'iphoneos', 'clang',
                            '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                            '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                            f'-D{define}=1', *inc,
                            '-c', str(IOS_SRC / src_name), '-o', str(obj),
                        ]
                        r = subprocess.run(cmd, capture_output=True, text=True)
                        self.assertEqual(r.returncode, 0, f'{game} {src_name} failed:\n{r.stderr}')
                        objs.append(str(obj))
                    nm = subprocess.run(['nm', '-u', *objs], capture_output=True, text=True, check=True)
                    hits = forbidden.findall(nm.stdout)
                    self.assertEqual(hits, [], f'{game} referenced forbidden !SHELL_PORT symbols: {hits}')


if __name__ == '__main__':
    unittest.main()
