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
        # W3 R2 #2: modal guard must be the first check so key-1 cannot open/close drawer behind a modal.
        guard_pos = toggle.index('if (self.presentedViewController) return;')
        drawer_pos = toggle.index('if (self.quickDrawer) {')
        self.assertLess(guard_pos, drawer_pos)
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
        self.assertIn('[self.startView pauseControllerPolling];', present_fn)
        self.assertIn('[weakSelf.startView resumeControllerPolling];', present_fn)
        self.assertIn('if (captureGamepad) [vc beginGamepadInputCapture];', present_fn)

        prep = _extract_method(self.main, '- (void)prepareAndStart {')
        self.assertIn('self.startView = startView;', prep)
        self.assertIn('startView.onManageUsers = ^{ [weak presentUserProfiles]; };', prep)

        toggle = _extract_method(self.main, '- (void)toggleQuickSettings {')
        self.assertIn('drawer.onManageUsers = ^{', toggle)
        self.assertIn('[d stopTimerKeepingGamepadCapture];', toggle)
        self.assertIn('[strongSelf presentUserProfiles];', toggle)

        manage_tapped = _extract_method(self.main, '- (void)manageUsersTapped {')
        self.assertIn('if (cb) {', manage_tapped)
        self.assertLess(manage_tapped.index('cb();'), manage_tapped.index('[self dismissTapped];'))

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

    def test_save_export_committed_snapshot_waits_and_refuses_on_busy_race(self):
        import zipfile
        probe = r'''
#import <Foundation/Foundation.h>
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "user_profile_view.h"

/* Real fs_host.c symbols exercised through runtime_fs_host_override + direct busy/dirty/generation checks. */
extern void *runtime_fs_host_override(const char *name);
extern int runtime_fs_save_busy(void);
extern int runtime_fs_save_dirty(void);
extern uint64_t runtime_fs_save_generation(void);
extern void runtime_account_uid(uint64_t out[2]);

typedef unsigned (*mount_save_fn)(const char *, const uint64_t *);
typedef unsigned (*mount_temp_fn)(const char *);
typedef unsigned (*create_file_fn)(const char *, int64_t);
typedef unsigned (*open_file_fn)(uint64_t *, const char *, int);
typedef unsigned (*write_file_fn)(uint64_t, int64_t, const void *, uint64_t, const int32_t *);
typedef void (*close_file_fn)(uint64_t);
typedef unsigned (*commit_fn)(const char *);

static _Atomic uint64_t gFakeClockNs = 10000000000ULL;
uint64_t runtime_now_ns(void) { return atomic_load(&gFakeClockNs); }
_Noreturn void runtime_fail(const char *m) { fprintf(stderr, "runtime_fail: %s\n", m); exit(99); }
void *runtime_module_base(const char *name) { (void)name; return NULL; }
void runtime_fs_log(const char *what, const char *path) { (void)what; (void)path; }
void dm_guest_write_prepare(void *p, size_t n) { (void)p; (void)n; }
void runtime_autoload_save_file_opened(const char *path) { (void)path; }
int runtime_romfs_owns(const char *path) { (void)path; return 0; }
int runtime_romfs_unmount(const char *name) { (void)name; return 0; }
int runtime_romfs_handle(uint64_t h) { (void)h; return 0; }
unsigned runtime_romfs_open(uint64_t *o, const char *p, int m) { (void)o; (void)p; (void)m; return 1; }
unsigned runtime_romfs_read(uint64_t *o, uint64_t h, int64_t off, void *b, uint64_t s) { (void)o; (void)h; (void)off; (void)b; (void)s; return 1; }
unsigned runtime_romfs_size(int64_t *o, uint64_t h) { (void)o; (void)h; return 1; }
void runtime_romfs_close(uint64_t h) { (void)h; }
unsigned runtime_romfs_entry_type(int *o, const char *p) { (void)o; (void)p; return 1; }
void hle_signal_system_event(void *e) { (void)e; }
void hle_bind_system_event(void *e, int v) { (void)e; (void)v; }

typedef struct {
    write_file_fn write_file;
    close_file_fn close_file;
    commit_fn commit;
    uint64_t handle;
} SlowWriterArgs;

static void *slow_save_writer(void *arg) {
    SlowWriterArgs *a = (SlowWriterArgs *)arg;
    usleep(120000);   /* hold open save write across initial export check */
    const char *part2 = "COMMITTED_PART2";
    assert(a->write_file(a->handle, 15, part2, 15, NULL) == 0);
    a->close_file(a->handle);
    assert(a->commit("save") == 0);
    return NULL;
}

int main(int argc, char **argv) {
    assert(argc == 3);
    const char *profileDir = argv[1];
    const char *zipDir = argv[2];
    setenv("TOTK_PROFILE_DIR", profileDir, 1);

    mount_save_fn mount_save = (mount_save_fn)runtime_fs_host_override("_ZN2nn2fs13MountSaveDataEPKcRKNS_7account3UidE");
    mount_temp_fn mount_temp = (mount_temp_fn)runtime_fs_host_override("_ZN2nn2fs21MountTemporaryStorageEPKc");
    create_file_fn create_file = (create_file_fn)runtime_fs_host_override("_ZN2nn2fs10CreateFileEPKcl");
    open_file_fn open_file = (open_file_fn)runtime_fs_host_override("_ZN2nn2fs8OpenFileEPNS0_10FileHandleEPKci");
    write_file_fn write_file = (write_file_fn)runtime_fs_host_override("_ZN2nn2fs9WriteFileENS0_10FileHandleElPKvmRKNS0_11WriteOptionE");
    close_file_fn close_file = (close_file_fn)runtime_fs_host_override("_ZN2nn2fs9CloseFileENS0_10FileHandleE");
    commit_fn commit = (commit_fn)runtime_fs_host_override("_ZN2nn2fs6CommitEPKc");
    assert(mount_save && mount_temp && create_file && open_file && write_file && close_file && commit);

    uint64_t uid[2] = {0, 0};
    runtime_account_uid(uid);
    assert(mount_save("save", uid) == 0);
    assert(mount_temp("temp") == 0);

    /* Put a scratch file in temp: to verify volatile temp/ does not contaminate save ZIP or busy state. */
    uint64_t gen0 = runtime_fs_save_generation();
    assert(create_file("temp:/scratch.tmp", 8) == 0);
    assert(!runtime_fs_save_busy());
    assert(runtime_fs_save_generation() == gen0);

    /* 1. Open save file for writing and leave it half-written -> export MUST refuse cleanly (code 5). */
    assert(create_file("save:/progress.sav", 30) == 0);
    uint64_t genAfterCreate = runtime_fs_save_generation();
    assert(genAfterCreate > gen0);
    uint64_t h = 0;
    assert(open_file(&h, "save:/progress.sav", 2 /* OPEN_WRITE */) == 0);
    const char *part1 = "HALFWRITTEN_01_";
    assert(write_file(h, 0, part1, 15, NULL) == 0);
    assert(runtime_fs_save_busy() == 1);

    @autoreleasepool {
        NSURL *saveURL = [NSURL fileURLWithPath:@(profileDir) isDirectory:YES];
        NSURL *outURL = [NSURL fileURLWithPath:@(zipDir) isDirectory:YES];
        NSDate *ts = [NSDate dateWithTimeIntervalSince1970:1798641466];

        NSError *err = nil;
        NSURL *refused = TOTKSaveExportCreateZipWithTimeout(saveURL, outURL, ts, 80, &err);
        assert(refused == nil && err != nil && err.code == 5);

        /* 2. Background writer finishes pwrite + close + commit while exporter waits across commit boundary. */
        SlowWriterArgs args = {write_file, close_file, commit, h};
        pthread_t th;
        assert(pthread_create(&th, NULL, slow_save_writer, &args) == 0);

        err = nil;
        NSURL *zipURL = TOTKSaveExportCreateZipWithTimeout(saveURL, outURL, ts, 2000, &err);
        pthread_join(th, NULL);
        assert(zipURL != nil && err == nil);
        assert(!runtime_fs_save_busy());
        assert(!runtime_fs_save_dirty());
        assert(runtime_fs_save_generation() > genAfterCreate);
        printf("ZIP=%s\n", zipURL.path.UTF8String);

        /* 3. Regression for W3 R2 #1: write + close WITHOUT commit, then advance clock > 3s so
           runtime_fs_save_busy() drops to 0 while runtime_fs_save_dirty() stays 1. Export MUST
           still refuse (code 5) until commit("save") clears dirty! */
        uint64_t h2 = 0;
        assert(open_file(&h2, "save:/progress.sav", 2 /* OPEN_WRITE */) == 0);
        const char *uncommitted = "UNCOMMITTED_99_";
        assert(write_file(h2, 0, uncommitted, 15, NULL) == 0);
        close_file(h2);
        assert(runtime_fs_save_busy() == 1);
        assert(runtime_fs_save_dirty() == 1);

        atomic_fetch_add(&gFakeClockNs, 5000000000ULL);   /* +5s (> 3s busy window) */
        assert(runtime_fs_save_busy() == 0);
        assert(runtime_fs_save_dirty() == 1);

        err = nil;
        NSURL *dirtyRefused = TOTKSaveExportCreateZipWithTimeout(saveURL, outURL, ts, 80, &err);
        assert(dirtyRefused == nil && err != nil && err.code == 5);

        /* Once committed, dirty clears and export succeeds with the newly committed contents. */
        assert(commit("save") == 0);
        assert(runtime_fs_save_busy() == 0);
        assert(runtime_fs_save_dirty() == 0);
        err = nil;
        NSDate *ts2 = [NSDate dateWithTimeIntervalSince1970:1798641467];
        NSURL *zipAfterCommit = TOTKSaveExportCreateZipWithTimeout(saveURL, outURL, ts2, 200, &err);
        assert(zipAfterCommit != nil && err == nil);
        printf("ZIP2=%s\n", zipAfterCommit.path.UTF8String);
    }
    puts("PASS_SAVE_SNAPSHOT");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='ios-save-snap-') as td:
            root = Path(td)
            profile = root / 'Documents/save'
            profile.mkdir(parents=True)
            zip_dir = root / 'zips'
            zip_dir.mkdir()
            src = root / 'probe.m'
            exe = root / 'probe'
            src.write_text(probe, encoding='utf-8')
            cmd = [
                'xcrun', 'clang', '-fobjc-arc', '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                '-DGAME_TOTK_RT=1',
                '-I', str(IOS_SRC), '-I', str(TOTK / 'runtime'),
                '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn/include'),
                str(src),
                str(IOS_SRC / 'user_profile_view.m'),
                str(TOTK / 'runtime/fs_host.c'),
                str(TOTK / 'runtime/account.c'),
                '-framework', 'Foundation', '-framework', 'CoreFoundation',
                '-o', str(exe),
            ]
            build = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe), str(profile), str(zip_dir)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('PASS_SAVE_SNAPSHOT', run.stdout)

            zip_line = next(l for l in run.stdout.splitlines() if l.startswith('ZIP='))
            zip_path = Path(zip_line.split('=', 1)[1])
            with zipfile.ZipFile(zip_path, 'r') as zf:
                names = zf.namelist()
                sav = [n for n in names if n.endswith('progress.sav')]
                self.assertEqual(len(sav), 1, names)
                self.assertEqual(zf.read(sav[0]), b'HALFWRITTEN_01_COMMITTED_PART2')
                self.assertFalse(any('/temp/' in n or n.endswith('scratch.tmp') for n in names), names)

            zip2_line = next(l for l in run.stdout.splitlines() if l.startswith('ZIP2='))
            zip2_path = Path(zip2_line.split('=', 1)[1])
            with zipfile.ZipFile(zip2_path, 'r') as zf:
                names2 = zf.namelist()
                sav2 = [n for n in names2 if n.endswith('progress.sav')]
                self.assertEqual(len(sav2), 1, names2)
                self.assertEqual(zf.read(sav2[0]), b'UNCOMMITTED_99_COMMITTED_PART2')

    def test_drawer_to_user_profile_continuous_gamepad_capture_handoff(self):
        mac_sdk_r = subprocess.run(['xcrun', '--sdk', 'macosx', '--show-sdk-path'], capture_output=True, text=True)
        if mac_sdk_r.returncode != 0 or not mac_sdk_r.stdout.strip():
            self.skipTest('macosx SDK required for Catalyst UIKit probe')
        mac_sdk = mac_sdk_r.stdout.strip()
        probe = r'''
#import <UIKit/UIKit.h>
#import "drawer_gamepad_nav.h"
#import "user_profile_view.h"
#include <assert.h>
#include <stdio.h>

static int gHistory[32];
static int gHistoryCount = 0;
static int gCaptureState = 0;
static int gOffCalls = 0;

void runtime_gamepad_text_capture(int on) {
    int v = on ? 1 : 0;
    if (gHistoryCount < 32) gHistory[gHistoryCount++] = v;
    gCaptureState = v;
    if (!v) gOffCalls++;
}

int main(void) {
    @autoreleasepool {
        /* 1. Drawer starts capture -> hands off via stopKeepingInputCapture -> TOTKUserProfileView takes over:
           runtime_gamepad_text_capture(0) MUST NOT be called during drawer stop or drawer nav dealloc! */
        TOTKUserProfileView *profileView = nil;
        @autoreleasepool {
            UISwitch *sw = [UISwitch new];
            TOTKDrawerGamepadNav *nav = [[TOTKDrawerGamepadNav alloc] initWithControls:@[sw] onDismiss:nil];
            [nav start];
            assert(nav.isActive && gCaptureState == 1 && gOffCalls == 0);

            [nav stopKeepingInputCapture];
            assert(!nav.isActive && gCaptureState == 1 && gOffCalls == 0);

            profileView = [[TOTKUserProfileView alloc] initWithFrame:CGRectMake(0, 0, 600, 400) onBack:^{}];
            [profileView beginGamepadInputCapture];
            assert(profileView.isCapturingGamepadInput && gCaptureState == 1 && gOffCalls == 0);
            /* nav deallocs when inner autoreleasepool exits: must STILL not release capture. */
        }
        assert(gCaptureState == 1 && gOffCalls == 0);

        /* 2. Dismissing TOTKUserProfileView releases capture exactly once; subsequent dealloc does not double-release. */
        [profileView performSelector:@selector(handleBack)];
        assert(!profileView.isCapturingGamepadInput && gCaptureState == 0 && gOffCalls == 1);
        profileView = nil;
        assert(gOffCalls == 1);

        /* 3. Verify dealloc alone releases capture if handleBack/endGamepadInputCapture was never called. */
        @autoreleasepool {
            TOTKUserProfileView *pv2 = [[TOTKUserProfileView alloc] initWithFrame:CGRectMake(0, 0, 600, 400) onBack:^{}];
            [pv2 beginGamepadInputCapture];
            assert(gCaptureState == 1 && gOffCalls == 1);
        }
        assert(gCaptureState == 0 && gOffCalls == 2);

        /* 4. Regression for W3 R2 #2: pressing keyboard 1 twice (toggleQuickSettings) while a modal
           (e.g. TOTKUserProfileViewController) is presented MUST be a no-op: never creates/closes a
           drawer behind the modal and never calls runtime_gamepad_text_capture(0). */
        @autoreleasepool {
            TOTKUserProfileView *modalProfile = [[TOTKUserProfileView alloc] initWithFrame:CGRectMake(0, 0, 600, 400) onBack:^{}];
            [modalProfile beginGamepadInputCapture];
            assert(gCaptureState == 1 && gOffCalls == 2);

            UIViewController *presentedModal = [UIViewController new];
            __block TOTKDrawerGamepadNav *drawerNav = nil;
            void (^toggleQuickSettings)(UIViewController *) = ^(UIViewController *presented) {
                if (presented) return;
                if (drawerNav) {
                    [drawerNav stop];
                    drawerNav = nil;
                    return;
                }
                UISwitch *sw = [UISwitch new];
                drawerNav = [[TOTKDrawerGamepadNav alloc] initWithControls:@[sw] onDismiss:nil];
                [drawerNav start];
            };

            /* Press key 1 twice while modal is presented -> both must be blocked. */
            toggleQuickSettings(presentedModal);
            assert(drawerNav == nil && gCaptureState == 1 && gOffCalls == 2);
            toggleQuickSettings(presentedModal);
            assert(drawerNav == nil && gCaptureState == 1 && gOffCalls == 2);

            /* Dismissing modal still releases capture cleanly once. */
            [modalProfile endGamepadInputCapture];
            assert(gCaptureState == 0 && gOffCalls == 3);
        }

        /* First sequence before handleBack contained only 1s and zero 0s. */
        assert(gHistoryCount >= 3 && gHistory[0] == 1 && gHistory[1] == 1 && gHistory[2] == 0);
        puts("PASS_CAPTURE_HANDOFF");
    }
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='ios-capture-handoff-') as td:
            root = Path(td)
            src = root / 'probe.m'
            exe = root / 'probe'
            src.write_text(probe, encoding='utf-8')
            cmd = [
                'xcrun', '--sdk', 'macosx', 'clang',
                '-target', 'arm64-apple-ios17.0-macabi',
                '-isysroot', mac_sdk,
                '-iframework', f'{mac_sdk}/System/iOSSupport/System/Library/Frameworks',
                '-fobjc-arc', '-Wall', '-Wextra', '-Werror', '-Wno-deprecated-declarations',
                '-DGAME_TOTK_RT=1',
                '-I', str(IOS_SRC), '-I', str(TOTK / 'runtime'),
                '-I', str(TOTK / 'third_party/d2r_gfx/gfx/nvn/include'),
                str(src),
                str(IOS_SRC / 'drawer_gamepad_nav.m'),
                str(IOS_SRC / 'user_profile_view.m'),
                str(TOTK / 'runtime/account.c'),
                '-framework', 'UIKit', '-framework', 'Foundation', '-framework', 'GameController',
                '-framework', 'QuartzCore', '-framework', 'CoreGraphics', '-framework', 'CoreFoundation',
                '-o', str(exe),
            ]
            # Stub runtime_fail / hle_* for account.c
            stubs = root / 'stubs.c'
            stubs.write_text(
                '#include <stdio.h>\n#include <stdlib.h>\n'
                '_Noreturn void runtime_fail(const char *m) { fprintf(stderr, "fail: %s\\n", m); exit(99); }\n'
                'void hle_signal_system_event(void *e) { (void)e; }\n'
                'void hle_bind_system_event(void *e, int v) { (void)e; (void)v; }\n',
                encoding='utf-8',
            )
            cmd.insert(-2, str(stubs))
            build = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            import os
            env = dict(os.environ, TOTK_PROFILE_DIR=str(root / 'profile'))
            run = subprocess.run([str(exe)], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('PASS_CAPTURE_HANDOFF', run.stdout)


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

                    for extra_src in ('user_profile_view.m', 'start_screen.m', 'advanced_view.m',
                                      'preflight_check.m', 'drawer_gamepad_nav.m'):
                        eobj = tmp / f'{label}_{extra_src}.o'
                        ecmd = [
                            'xcrun', '--sdk', 'iphoneos', 'clang',
                            '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                            '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                            *defs, *inc_native, '-c', str(IOS_SRC / extra_src), '-o', str(eobj),
                        ]
                        er = subprocess.run(ecmd, capture_output=True, text=True, timeout=60)
                        self.assertEqual(er.returncode, 0, f'{label} {extra_src} failed:\n{er.stderr}')

                    fs_obj = tmp / f'{label}_fs_host.o'
                    fs_cmd = [
                        'xcrun', '--sdk', 'iphoneos', 'clang',
                        '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                        '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                        '-DGAME_TOTK_RT=1', *defs, *inc_native,
                        '-c', str(TOTK / 'runtime/fs_host.c'), '-o', str(fs_obj),
                    ]
                    fr = subprocess.run(fs_cmd, capture_output=True, text=True, timeout=60)
                    self.assertEqual(fr.returncode, 0, f'{label} fs_host.c failed:\n{fr.stderr}')
                    fs_nm = subprocess.check_output(['nm', '-g', str(fs_obj)], text=True)
                    self.assertIn('_runtime_fs_save_busy', fs_nm)
                    self.assertIn('_runtime_fs_save_dirty', fs_nm)
                    self.assertIn('_runtime_fs_save_generation', fs_nm)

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
                    for src_name in ('main.m', 'drawer_gamepad_nav.m', 'preflight_check.m', 'user_profile_view.m', 'start_screen.m', 'advanced_view.m'):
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
