"""W3-2: iPadOS GCMouse + Key 1 toggle in shared/runtime/gamepad.m (Zelda TARGET_OS_IPHONE only)
and standalone SHELL_PORT-safe TOTKDrawerGamepadNav in games/totk/ios/Sources/drawer_gamepad_nav.{h,m}."""
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOTK = ROOT / 'games/totk'
GFX = TOTK / 'third_party/d2r_gfx/gfx/nvn'
SHARED = ROOT / 'shared/runtime'
IOS_SRC = TOTK / 'ios/Sources'


def _sdk_path(sdk):
    if sys.platform != 'darwin' or not shutil.which('xcrun'):
        return None
    r = subprocess.run(['xcrun', '--sdk', sdk, '--show-sdk-path'], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


GAMEPAD_IOS_BEHAVIORAL_PROBE = textwrap.dedent(r"""
#import <Foundation/Foundation.h>
#import <GameController/GameController.h>
#include <TargetConditionals.h>
#include "runtime.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if !TARGET_OS_IPHONE
#error "Expected TARGET_OS_IPHONE == 1 (Mac Catalyst probe)"
#endif

static uint64_t fakeNow = 1000000000ull;
uint64_t runtime_now_ns(void) { return fakeNow; }
void runtime_fail(const char *reason) { fprintf(stderr, "runtime_fail: %s\n", reason); abort(); }
void runtime_feedback_attach(GCController *c) { (void)c; }
void runtime_feedback_detach(GCController *c) { (void)c; }
void runtime_feedback_quiet(void) {}
void runtime_feedback_motion_source_changed(void) {}
void runtime_hid_feedback_stats(uint64_t *values, uint64_t *reads) { if (values) *values = 0; if (reads) *reads = 0; }
int runtime_handheld_mode(void) { return 0; }
void runtime_front_request_close(void) { abort(); }
void runtime_front_text_input_cancel(void) {}
int runtime_front_text_input(const RuntimeTextRequest *req, char *out, size_t size) { (void)req; (void)out; (void)size; return 0; }
void runtime_survey_cancel_user(void) {}
void runtime_autoload_user_input(void) {}
int runtime_survey_command(const char *line) { (void)line; return 0; }
int runtime_hid_feedback_flag(const char *name, int v) { (void)name; (void)v; return 0; }
void runtime_rumble_set(unsigned side, float al, float fl, float ah, float fh) { (void)side; (void)al; (void)fl; (void)ah; (void)fh; }
int runtime_output_modes(void) { return 0; }
int runtime_output_mode_set(int mode) { (void)mode; return 0; }
int runtime_output_res(unsigned *w, unsigned *h) { (void)w; (void)h; return 0; }
void runtime_front_capture_frame(const char *path) { (void)path; }
void runtime_front_resize_aspect(double r) { (void)r; }
float runtime_aspect_ratio(void) { return 0; }
int runtime_aspect_set_ratio(float r) { (void)r; return 0; }
int runtime_cheats_count(void) { return 0; }
const char *runtime_cheats_name(int i) { (void)i; return ""; }
int runtime_cheats_state(int i) { (void)i; return 0; }
int runtime_cheats_set(int i, int on) { (void)i; (void)on; return 0; }
void runtime_cheats_reload_async(void) {}
int runtime_gyro_enabled(void) { return 1; }

static int settingsToggleCount = 0;

#include "gamepad.m"

void runtime_settings_toggle(void) { settingsToggleCount++; }

#ifndef GAMEPAD_ZELDA_IOS_INPUT
#error "GAMEPAD_ZELDA_IOS_INPUT must be active for Zelda TARGET_OS_IPHONE builds"
#endif

void probe_input_setup(void);
void probe_input_read(uint64_t *buttons, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry);

int main(void) { @autoreleasepool {
    mouseTicksByHand = 1;
    load_controller_map();
    probe_input_setup();

    /* 1. GCKeyCodeOne triggers weak runtime_settings_toggle() once per press when !textCapture && !keyboardPaused. */
    assert(settingsToggleCount == 0);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);
    assert(settingsToggleCount == 1);
    /* Key repeat while held does NOT double-toggle. */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);
    assert(settingsToggleCount == 1);
    /* Release then press again toggles a second time. */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, NO) == 1);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);
    assert(settingsToggleCount == 2);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, NO) == 1);

    /* When keyboardPaused (UIKit text field active), key 1 does not toggle drawer. */
    runtime_keyboard_capture(1);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);
    assert(settingsToggleCount == 2);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, NO) == 1);
    runtime_keyboard_capture(0);

    /* 2. GCMouse move / buttons / scroll are ignored while mouse mode is disabled. */
    assert(runtime_mouse_enabled() == 0);
    ios_mouse_moved(20.0f, 10.0f);
    mouse_tick();
    ios_mouse_button(0, YES);
    ios_mouse_button(1, YES);
    ios_mouse_scroll(0.0f, 1.0f);
    uint64_t buttons = 0; int32_t lx = 0, ly = 0, rx = 0, ry = 0;
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(buttons == 0 && rx == 0 && ry == 0 && mouseButtons == 0);

    /* 3. Enable mouse mode: GCMouse move feeds right stick (with Y-up -> Y-down sign flip),
       leftButton / rightButton feed mouseButtons & input.c, and scroll feeds aux buttons 3 / 4. */
    assert(runtime_mouse_set(1) == 1);
    ios_mouse_moved(20.0f, 10.0f);
    mouse_tick();
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(rx > 0 && ry > 0);   /* +deltaX -> right (+rx), +deltaY (up in GCMouse) -> up (+ry) */

    ios_mouse_button(0, YES);
    assert((mouseButtons & (1u << 0)) != 0);
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(buttons != 0);       /* left click drives attack (Y) */
    ios_mouse_button(0, NO);
    assert((mouseButtons & (1u << 0)) == 0);

    ios_mouse_button(1, YES);
    assert((mouseButtons & (1u << 1)) != 0);
    ios_mouse_button(1, NO);
    assert((mouseButtons & (1u << 1)) == 0);

    /* Scroll up -> button 3, scroll down -> button 4, zero -> both released. */
    ios_mouse_scroll(0.0f, 1.0f);
    assert((mouseButtons & (1u << 3)) != 0 && (mouseButtons & (1u << 4)) == 0);
    ios_mouse_scroll(0.0f, -1.0f);
    assert((mouseButtons & (1u << 4)) != 0 && (mouseButtons & (1u << 3)) == 0);
    ios_mouse_scroll(0.0f, 0.0f);
    assert((mouseButtons & ((1u << 3) | (1u << 4))) == 0);

    /* 4. Hold keyboard W (stick) + keyboard J (button -> pending edge), mouse move + left button + scroll,
       touch pad sticks/buttons, AND controller state/pressedEdges, then open drawer via
       runtime_gamepad_text_capture(1) WITHOUT draining first: the VERY FIRST frame read after opening the
       drawer must be completely zeroed (no leaked pending/pressed button or stick state). */
    runtime_input_key(13, 1);   /* W -> left stick up */
    runtime_input_key(38, 1);   /* J -> A button (latches pending edge in input.c) */
    ios_mouse_moved(25.0f, -15.0f);
    mouse_tick();
    ios_mouse_button(0, YES);   /* left click (latches pending edge in input.c) */
    ios_mouse_scroll(0.0f, 1.0f);
    RuntimeGamepadState ts = {.connected = 1, .buttons = 1ull << 0, .lx = 24000, .ly = -16000, .rx = 10000, .ry = 8000};
    runtime_touch_pad_set(&ts);
    pthread_mutex_lock(&gamepadLock);
    gamepadState = (RuntimeGamepadState){.connected = 1, .buttons = 1ull << 3, .lx = -20000, .ly = 20000, .rx = -12000, .ry = 12000};
    pressedEdges = 1ull << 2;
    pthread_mutex_unlock(&gamepadLock);

    runtime_gamepad_text_capture(1);
    assert(runtime_gamepad_game_input() == 0);
    assert(mouseButtons == 0);
    /* VERY FIRST read immediately after entering textCapture(1) must leak ZERO buttons or sticks! */
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(buttons == 0 && lx == 0 && ly == 0 && rx == 0 && ry == 0);

    /* Key 1 CAN toggle runtime_settings_toggle() during textCapture(1) (to close the drawer) when !keyboardPaused,
       without double-toggling on key repeat; real UITextField pause (keyboardPaused) still blocks key 1. */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);
    assert(settingsToggleCount == 3);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);   /* repeat while held does not double-toggle */
    assert(settingsToggleCount == 3);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, NO) == 1);
    runtime_keyboard_capture(1);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);
    assert(settingsToggleCount == 3);   /* UITextField pause blocks key 1 */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, NO) == 1);
    runtime_keyboard_capture(0);

    /* Normal keys, mouse movement, mouse buttons, scroll, and touch input are blocked during textCapture(1). */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeKeyW, YES) == 1);
    ios_mouse_moved(30.0f, 30.0f);
    mouse_tick();
    ios_mouse_button(0, YES);
    ios_mouse_button(1, YES);
    ios_mouse_scroll(0.0f, 1.0f);
    runtime_touch_pad_set(&ts);
    assert(mouseButtons == 0);
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(buttons == 0 && lx == 0 && ly == 0 && rx == 0 && ry == 0);

    /* 5. Close drawer via runtime_gamepad_text_capture(0): stale touch state cleared on enter must not leak,
       and once physical inputs release, game input resumes. */
    runtime_gamepad_text_capture(0);
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);   /* transitions textCapture 2 -> 0 */
    assert(buttons == 0 && lx == 0 && ly == 0 && rx == 0 && ry == 0);
    assert(runtime_gamepad_game_input() == 1);
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(buttons == 0 && lx == 0 && ly == 0 && rx == 0 && ry == 0);

    /* Key 1 opening drawer synchronously inside toggle callback must NOT lose iosKeyOneDown on repeat! */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);
    assert(settingsToggleCount == 4);
    runtime_gamepad_text_capture(1);   /* simulate toggle opening drawer while key 1 is still held */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);   /* repeat while held MUST NOT close */
    assert(settingsToggleCount == 4);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, NO) == 1);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, YES) == 1);   /* fresh press closes drawer */
    assert(settingsToggleCount == 5);
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeOne, NO) == 1);
    runtime_gamepad_text_capture(0);
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(runtime_gamepad_game_input() == 1);

    /* Normal keys and GCMouse work again after drawer closes. */
    assert(gamepad_zelda_ios_key_hook(GCKeyCodeKeyW, YES) == 0);  /* not blocked; falls through to mac_key_code */
    ios_mouse_moved(20.0f, 0.0f);
    mouse_tick();
    probe_input_read(&buttons, &lx, &ly, &rx, &ry);
    assert(rx > 0);

    /* Mouse disconnect releases held buttons cleanly. */
    ios_mouse_button(0, YES);
    assert((mouseButtons & 1u) != 0);
    detach_mouse(nil);
    assert(mouseButtons == 0);
    runtime_mouse_set(0);

    puts("pass: ios zelda gcmouse + key1 + text_capture");
    return 0;
}}
""")

INPUT_TU = textwrap.dedent(r"""
#include "input.c"
#include <assert.h>

void probe_input_setup(void) {
    uint32_t id = 0;
    initialize();
    supported_ids(&id, 1);
    supported_styles(1);
}

void probe_input_read(uint64_t *buttons, int32_t *lx, int32_t *ly, int32_t *rx, int32_t *ry) {
    uint32_t id = 0;
    NpadState st = {0};
    assert(full_states(&st, 1, &id) == 1);
    *buttons = st.buttons; *lx = st.lx; *ly = st.ly; *rx = st.rx; *ry = st.ry;
}
""")

DRAWER_NAV_STRONG_PROBE = textwrap.dedent(r"""
#import <UIKit/UIKit.h>
#import "drawer_gamepad_nav.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>

static int gCaptureOnCalls = 0;
static int gCaptureOffCalls = 0;
static int gCaptureState = 0;

void runtime_gamepad_text_capture(int on) {
    gCaptureState = on ? 1 : 0;
    if (on) gCaptureOnCalls++;
    else gCaptureOffCalls++;
}

@interface TrackedSegmentedControl : UISegmentedControl
@property(nonatomic, assign) UIControlEvents lastEvents;
@property(nonatomic, assign) int eventCount;
@end
@implementation TrackedSegmentedControl
- (void)sendActionsForControlEvents:(UIControlEvents)controlEvents {
    self.lastEvents = controlEvents;
    self.eventCount++;
    [super sendActionsForControlEvents:controlEvents];
}
@end

@interface TrackedSwitch : UISwitch
@property(nonatomic, assign) UIControlEvents lastEvents;
@property(nonatomic, assign) int eventCount;
@end
@implementation TrackedSwitch
- (void)sendActionsForControlEvents:(UIControlEvents)controlEvents {
    self.lastEvents = controlEvents;
    self.eventCount++;
    [super sendActionsForControlEvents:controlEvents];
}
@end

@interface TrackedSlider : UISlider
@property(nonatomic, assign) UIControlEvents lastEvents;
@property(nonatomic, assign) int eventCount;
@end
@implementation TrackedSlider
- (void)sendActionsForControlEvents:(UIControlEvents)controlEvents {
    self.lastEvents = controlEvents;
    self.eventCount++;
    [super sendActionsForControlEvents:controlEvents];
}
@end

@interface TrackedButton : UIButton
@property(nonatomic, assign) UIControlEvents lastEvents;
@property(nonatomic, assign) int eventCount;
@end
@implementation TrackedButton
- (void)sendActionsForControlEvents:(UIControlEvents)controlEvents {
    self.lastEvents = controlEvents;
    self.eventCount++;
    [super sendActionsForControlEvents:controlEvents];
}
@end

@interface ProbeSink : NSObject
- (void)onTargetBtn:(id)s;
@end
@implementation ProbeSink
- (void)onTargetBtn:(id)s { (void)s; }
@end

int main(void) { @autoreleasepool {
    ProbeSink *sink = [ProbeSink new];

    TrackedSegmentedControl *seg = [[TrackedSegmentedControl alloc] initWithItems:@[@"30", @"40", @"60", @"120"]];
    seg.selectedSegmentIndex = 0;
    [seg setEnabled:NO forSegmentAtIndex:1];   /* simulate 60 Hz display disabling 40 fps segment */

    TrackedSwitch *sw = [TrackedSwitch new];
    sw.on = YES;

    TrackedSlider *slider = [TrackedSlider new];
    slider.minimumValue = 0.15f;
    slider.maximumValue = 0.90f;
    slider.value = 0.30f;

    TrackedButton *actionBtn = [TrackedButton buttonWithConfiguration:[UIButtonConfiguration tintedButtonConfiguration]
                                                        primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
        (void)a;
    }]];

    TrackedButton *targetBtn = [TrackedButton buttonWithType:UIButtonTypeSystem];
    [targetBtn addTarget:sink action:@selector(onTargetBtn:) forControlEvents:UIControlEventTouchUpInside];

    __block int dismissCount = 0;
    TOTKDrawerGamepadNav *nav = [[TOTKDrawerGamepadNav alloc] initWithControls:@[seg, sw, slider, actionBtn, targetBtn]
                                                                     onDismiss:^{ dismissCount++; }];
    nav.sliderStepFraction = 0.10f;

    /* Start blocks game input and highlights row 0. */
    assert(!nav.isActive && gCaptureState == 0);
    [nav start];
    assert(nav.isActive && gCaptureState == 1 && gCaptureOnCalls == 1 && gCaptureOffCalls == 0);
    assert(nav.focusedIndex == 0);
    assert(seg.layer.borderWidth == 2.0 && sw.layer.borderWidth == 0.0);

    /* Right on segmented control skips disabled index 1 -> jumps to index 2 and fires ValueChanged. */
    [nav handleInputUp:NO down:NO left:NO right:YES buttonA:NO buttonB:NO timestamp:1.00];
    assert(seg.selectedSegmentIndex == 2 && seg.eventCount == 1 && seg.lastEvents == UIControlEventValueChanged);
    /* Held right within 0.35s debounce window does NOT advance again. */
    [nav handleInputUp:NO down:NO left:NO right:YES buttonA:NO buttonB:NO timestamp:1.20];
    assert(seg.selectedSegmentIndex == 2 && seg.eventCount == 1);
    /* Held right past 0.35s auto-repeats -> index 3. */
    [nav handleInputUp:NO down:NO left:NO right:YES buttonA:NO buttonB:NO timestamp:1.40];
    assert(seg.selectedSegmentIndex == 3 && seg.eventCount == 2 && seg.lastEvents == UIControlEventValueChanged);
    /* Release direction. */
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:1.45];

    /* Down moves focus to UISwitch (row 1); buttonA toggles switch once with ValueChanged. */
    [nav handleInputUp:NO down:YES left:NO right:NO buttonA:NO buttonB:NO timestamp:1.50];
    assert(nav.focusedIndex == 1 && seg.layer.borderWidth == 0.0 && sw.layer.borderWidth == 2.0);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:1.55];
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:YES buttonB:NO timestamp:1.60];
    assert(sw.isOn == NO && sw.eventCount == 1 && sw.lastEvents == UIControlEventValueChanged);
    /* Held buttonA does NOT double-toggle. */
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:YES buttonB:NO timestamp:2.20];
    assert(sw.isOn == NO && sw.eventCount == 1);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.25];

    /* Down moves focus to UISlider (row 2); right increases by 10% of 0.75 = 0.075. */
    [nav handleInputUp:NO down:YES left:NO right:NO buttonA:NO buttonB:NO timestamp:2.30];
    assert(nav.focusedIndex == 2 && slider.layer.borderWidth == 2.0);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.35];
    [nav handleInputUp:NO down:NO left:NO right:YES buttonA:NO buttonB:NO timestamp:2.40];
    assert(fabsf(slider.value - 0.375f) < 0.001f && slider.eventCount == 1 && slider.lastEvents == UIControlEventValueChanged);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.45];
    [nav handleInputUp:NO down:NO left:YES right:NO buttonA:NO buttonB:NO timestamp:2.50];
    assert(fabsf(slider.value - 0.300f) < 0.001f && slider.eventCount == 2 && slider.lastEvents == UIControlEventValueChanged);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.55];

    /* Down moves focus to UIAction button (row 3); buttonA triggers PrimaryActionTriggered once. */
    [nav handleInputUp:NO down:YES left:NO right:NO buttonA:NO buttonB:NO timestamp:2.60];
    assert(nav.focusedIndex == 3);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.65];
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:YES buttonB:NO timestamp:2.70];
    assert(actionBtn.eventCount == 1 && actionBtn.lastEvents == UIControlEventPrimaryActionTriggered);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.75];

    /* Down moves focus to target/action button (row 4); buttonA triggers TouchUpInside once. */
    [nav handleInputUp:NO down:YES left:NO right:NO buttonA:NO buttonB:NO timestamp:2.80];
    assert(nav.focusedIndex == 4);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.85];
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:YES buttonB:NO timestamp:2.90];
    assert(targetBtn.eventCount == 1 && targetBtn.lastEvents == UIControlEventTouchUpInside);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:2.95];

    /* Up moves focus back to row 3. */
    [nav handleInputUp:YES down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:3.00];
    assert(nav.focusedIndex == 3);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:NO timestamp:3.05];

    /* buttonB dismisses: stops nav, clears highlights, restores game input, invokes onDismiss once. */
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:YES timestamp:3.10];
    assert(!nav.isActive && dismissCount == 1);
    assert(gCaptureState == 0 && gCaptureOffCalls == 1);
    assert(actionBtn.layer.borderWidth == 0.0 && targetBtn.layer.borderWidth == 0.0);

    /* Idempotent stop does not double-restore. */
    [nav stop];
    assert(gCaptureOffCalls == 1);

    puts("pass: drawer_gamepad_nav behavioral");
    return 0;
}}
""")

DRAWER_NAV_WEAK_SHELL_PORT_PROBE = textwrap.dedent(r"""
#import <UIKit/UIKit.h>
#import "drawer_gamepad_nav.h"
#include <assert.h>
#include <stdio.h>

/* Intentionally does NOT define runtime_gamepad_text_capture: verifies weak fallback links & runs
   with zero undefined symbols on SHELL_PORT builds such as GAME_PLA / GAME_RDR. */
int main(void) { @autoreleasepool {
    UISwitch *sw = [UISwitch new];
    __block int dismissed = 0;
    TOTKDrawerGamepadNav *nav = [[TOTKDrawerGamepadNav alloc] initWithControls:@[sw] onDismiss:^{ dismissed++; }];
    [nav start];
    assert(nav.isActive && nav.focusedIndex == 0);
    [nav handleInputUp:NO down:NO left:NO right:NO buttonA:NO buttonB:YES timestamp:1.0];
    assert(!nav.isActive && dismissed == 1);
    puts("pass: drawer_gamepad_nav weak shell_port");
    return 0;
}}
""")


class IosGcMouseAndDrawerContractTests(unittest.TestCase):
    def setUp(self):
        self.gamepad = (SHARED / 'gamepad.m').read_text()
        self.core = (SHARED / 'gamepad_core.h').read_text()
        self.nav_h = (IOS_SRC / 'drawer_gamepad_nav.h').read_text()
        self.nav_m = (IOS_SRC / 'drawer_gamepad_nav.m').read_text()

    def test_gamepad_gcmouse_and_key1_zelda_ios_contracts(self):
        self.assertIn(
            '#if TARGET_OS_IPHONE && defined(TOTK_GAMEPAD_GAME_H) && !defined(GAME_ARK) && !defined(GAME_CP77) && !defined(GAME_FEFW) && !defined(GAME_DKB) && !defined(GAME_POKOPIA)',
            self.gamepad,
        )
        self.assertIn('#define GAMEPAD_ZELDA_IOS_INPUT 1', self.gamepad)
        for token in (
            'extern void runtime_settings_toggle(void) __attribute__((weak_import));',
            'GCMouseDidConnectNotification',
            'GCMouseDidDisconnectNotification',
            'GCMouse.mice',
            'mi.mouseMovedHandler',
            'mi.leftButton.pressedChangedHandler',
            'mi.rightButton.pressedChangedHandler',
            'mi.scroll.valueChangedHandler',
            'GCKeyCodeOne',
            'runtime_mouse_enabled()',
            'atomic_load(&textCapture)',
            'runtime_mouse_move',
            'runtime_mouse_button',
            'runtime_mouse_release()',
            'gamepad_zelda_ios_text_capture_enter()',
        ):
            self.assertIn(token, self.gamepad)
        # Minimal guarded hook calls in gamepad_core.h
        for hook in (
            '#ifdef GAMEPAD_ZELDA_IOS_INPUT',
            'gamepad_zelda_ios_key_hook(code, pressed)',
            'gamepad_zelda_ios_keyboard_detach()',
            'gamepad_zelda_ios_start(center)',
        ):
            self.assertIn(hook, self.core)

    def test_drawer_gamepad_nav_contracts(self):
        self.assertIn('@interface TOTKDrawerGamepadNav : NSObject', self.nav_h)
        self.assertIn('initWithControls:(NSArray<UIControl *> *)controls', self.nav_h)
        for token in (
            '__attribute__((weak)) void runtime_gamepad_text_capture(int on)',
            'dispatch_get_main_queue()',
            'GCController.current.extendedGamepad',
            'UIControlEventValueChanged',
            'UISegmentedControl.class',
            'UISlider.class',
            'UISwitch.class',
            'UIButton.class',
            'buttonA.isPressed',
            'buttonB.isPressed',
        ):
            self.assertIn(token, self.nav_m)


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'requires macOS with Xcode toolchain')
class IosGcMouseAndDrawerCompileAndSymbolTests(unittest.TestCase):
    def test_gamepad_iphoneos_and_macosx_werror_and_isolation(self):
        ios_sdk = _sdk_path('iphoneos')
        mac_sdk = _sdk_path('macosx')
        if not ios_sdk or not mac_sdk:
            self.skipTest('iphoneos and macosx SDKs are required')
        variants = (
            ('totk', []),
            ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1']),
            ('tk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1']),
            ('bw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1']),
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for sdk_name, sdk_path, arch_flags in (
                ('iphoneos', ios_sdk, ['-arch', 'arm64', '-mios-version-min=17.0']),
                ('macosx', mac_sdk, ['-arch', 'arm64']),
            ):
                for name, defs in variants:
                    with self.subTest(sdk=sdk_name, variant=name):
                        obj = tmp / f'{sdk_name}_{name}_gamepad.o'
                        cmd = [
                            'xcrun', '--sdk', sdk_name, 'clang', *arch_flags, '-isysroot', sdk_path,
                            '-std=gnu11', '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                            '-Wno-deprecated-declarations', '-DGAME_TOTK_RT=1', *defs,
                            '-I', str(TOTK / 'runtime'), '-I', str(GFX), '-I', str(GFX / 'include'),
                            '-c', str(TOTK / 'runtime/gamepad.m'), '-o', str(obj),
                        ]
                        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                        self.assertEqual(r.returncode, 0, f'{sdk_name} {name} failed:\n{r.stderr}')
                        nm_m = subprocess.check_output(['nm', '-m', str(obj)], text=True)
                        if sdk_name == 'iphoneos':
                            self.assertIn('OBJC_CLASS_$_GCMouse', nm_m)
                            self.assertIn('_GCKeyCodeOne', nm_m)
                            self.assertIn('weak external _runtime_settings_toggle', nm_m)
                        else:
                            self.assertNotIn('GCMouse', nm_m)
                            self.assertNotIn('GCKeyCodeOne', nm_m)

            # Non-Zelda ports on iphoneos must stay clean and free of Zelda GCMouse symbols.
            for port, pdef in (
                ('acnh', 'GAME_ACNH'),
                ('odyssey', 'GAME_ODYSSEY'),
                ('mk8dx', 'GAME_MK8DX'),
                ('aocx', 'GAME_AOCX'),
                ('pla', 'GAME_PLA'),
                ('eow', 'GAME_EOW'),
                ('oot', 'GAME_OOT'),
            ):
                pdir = ROOT / 'games' / port / 'runtime'
                if not (pdir / 'gamepad.m').exists():
                    continue
                with self.subTest(non_zelda_port=port):
                    obj = tmp / f'iphoneos_{port}_gamepad.o'
                    cmd = [
                        'xcrun', '--sdk', 'iphoneos', 'clang', '-arch', 'arm64', '-mios-version-min=17.0',
                        '-isysroot', ios_sdk, '-std=gnu11', '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                        '-Wno-deprecated-declarations', f'-D{pdef}=1',
                        '-I', str(pdir), '-c', str(pdir / 'gamepad.m'), '-o', str(obj),
                    ]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, f'{port} failed:\n{r.stderr}')
                    nm_m = subprocess.check_output(['nm', '-m', str(obj)], text=True)
                    self.assertNotIn('GCMouse', nm_m)
                    if port == 'pla':
                        self.assertIn('external _runtime_gamepad_text_capture', nm_m)
                        # Also verify GAME_PLA macosx build stays clean.
                        mac_obj = tmp / 'macosx_pla_gamepad.o'
                        r_mac = subprocess.run([
                            'xcrun', '--sdk', 'macosx', 'clang', '-arch', 'arm64', '-isysroot', mac_sdk,
                            '-std=gnu11', '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                            '-Wno-deprecated-declarations', '-DGAME_PLA=1',
                            '-I', str(pdir), '-c', str(pdir / 'gamepad.m'), '-o', str(mac_obj),
                        ], capture_output=True, text=True, timeout=60)
                        self.assertEqual(r_mac.returncode, 0, f'macosx pla failed:\n{r_mac.stderr}')

            # Non-Zelda TOTK-runtime siblings (DKB / Pokopia) must also exclude Zelda iOS GCMouse hook.
            for sibling, sdef in (('dkb', 'GAME_DKB'), ('pkp', 'GAME_POKOPIA')):
                with self.subTest(sibling=sibling):
                    obj = tmp / f'iphoneos_{sibling}_gamepad.o'
                    cmd = [
                        'xcrun', '--sdk', 'iphoneos', 'clang', '-arch', 'arm64', '-mios-version-min=17.0',
                        '-isysroot', ios_sdk, '-std=gnu11', '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                        '-Wno-deprecated-declarations', '-DGAME_TOTK_RT=1', f'-D{sdef}=1', '-DGAME_NS2=1',
                        '-I', str(TOTK / 'runtime'), '-I', str(GFX), '-I', str(GFX / 'include'),
                        '-c', str(TOTK / 'runtime/gamepad.m'), '-o', str(obj),
                    ]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, f'{sibling} failed:\n{r.stderr}')
                    nm_m = subprocess.check_output(['nm', '-m', str(obj)], text=True)
                    self.assertNotIn('GCMouse', nm_m)

    def test_drawer_gamepad_nav_zelda_and_shell_port_werror_and_nm(self):
        ios_sdk = _sdk_path('iphoneos')
        if not ios_sdk:
            self.skipTest('iphoneos SDK is required')
        forbidden = re.compile(
            r'\b_(runtime_gamepad_text_capture|runtime_settings_toggle|runtime_capture_press|'
            r'nvn_fps_lock|nvn_fps_lock_set|front_display_link_hz|front_host_screen_max_hz|'
            r'front_hdr_headroom|fps_overlay_value|fps_overlay_hud_mode)\b'
        )
        targets = (
            ('totk', []),
            ('botw190', ['-DGAME_BOTW=1', '-DGAME_BOTW190=1']),
            ('tk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1']),
            ('bw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1']),
            ('acnh', ['-DGAME_ACNH=1']),
            ('odyssey', ['-DGAME_ODYSSEY=1']),
            ('pla', ['-DGAME_PLA=1']),
            ('mk8dx', ['-DGAME_MK8DX=1']),
            ('rdr', ['-DGAME_RDR=1']),
            ('aocx', ['-DGAME_AOCX=1']),
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for label, defs in targets:
                with self.subTest(target=label):
                    obj = tmp / f'drawer_nav_{label}.o'
                    cmd = [
                        'xcrun', '--sdk', 'iphoneos', 'clang', '-arch', 'arm64', '-target', 'arm64-apple-ios26.0',
                        '-isysroot', ios_sdk, '-fobjc-arc', '-Wall', '-Wextra', '-Werror',
                        *defs, '-I', str(IOS_SRC),
                        '-c', str(IOS_SRC / 'drawer_gamepad_nav.m'), '-o', str(obj),
                    ]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, f'{label} compile failed:\n{r.stderr}')
                    nm_u = subprocess.check_output(['nm', '-u', str(obj)], text=True)
                    hits = forbidden.findall(nm_u)
                    self.assertEqual(hits, [], f'{label} leaked undefined runtime symbols: {hits}')
                    nm_m = subprocess.check_output(['nm', '-m', str(obj)], text=True)
                    self.assertIn('weak external _runtime_gamepad_text_capture', nm_m)


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'requires macOS with Mac Catalyst support')
class IosGcMouseAndDrawerBehavioralTests(unittest.TestCase):
    def _catalyst_base(self):
        mac_sdk = _sdk_path('macosx')
        if not mac_sdk:
            self.skipTest('macosx SDK is required')
        return [
            'xcrun', '--sdk', 'macosx', 'clang',
            '-target', 'arm64-apple-ios17.0-macabi',
            '-isysroot', mac_sdk,
            '-iframework', f'{mac_sdk}/System/iOSSupport/System/Library/Frameworks',
            '-fobjc-arc', '-Wall', '-Wextra', '-Werror', '-Wno-deprecated-declarations',
        ]

    def test_zelda_ios_gcmouse_key1_and_text_capture_behavior(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            probe_m = tmp / 'probe_gcmouse.m'
            input_c = tmp / 'probe_input.c'
            exe = tmp / 'probe_gcmouse'
            probe_m.write_text(GAMEPAD_IOS_BEHAVIORAL_PROBE)
            input_c.write_text(INPUT_TU)
            cmd = [
                *self._catalyst_base(), '-std=gnu11', '-DGAME_TOTK_RT=1',
                '-I', str(TOTK / 'runtime'), '-I', str(GFX), '-I', str(GFX / 'include'),
                '-Wl,-undefined,dynamic_lookup', '-Wl,-dead_strip',
                str(probe_m), str(input_c),
                str(TOTK / 'runtime/motion_fusion.c'),
                str(TOTK / 'runtime/input_prompts.m'),
                '-framework', 'Foundation', '-framework', 'GameController',
                '-framework', 'CoreGraphics', '-framework', 'CoreText',
                '-o', str(exe),
            ]
            build = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            self.assertEqual(build.returncode, 0, f'compile failed:\n{build.stderr}')
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('pass: ios zelda gcmouse + key1 + text_capture', run.stdout)

    def test_drawer_gamepad_nav_behavior_and_weak_shell_port_link(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # 1. Strong runtime_gamepad_text_capture override + full UIControl navigation behavior
            strong_m = tmp / 'probe_nav_strong.m'
            strong_exe = tmp / 'probe_nav_strong'
            strong_m.write_text(DRAWER_NAV_STRONG_PROBE)
            cmd_strong = [
                *self._catalyst_base(),
                '-I', str(IOS_SRC),
                str(IOS_SRC / 'drawer_gamepad_nav.m'), str(strong_m),
                '-framework', 'UIKit', '-framework', 'Foundation',
                '-framework', 'GameController', '-framework', 'QuartzCore', '-framework', 'CoreGraphics',
                '-o', str(strong_exe),
            ]
            b1 = subprocess.run(cmd_strong, capture_output=True, text=True, timeout=120)
            self.assertEqual(b1.returncode, 0, f'strong nav compile failed:\n{b1.stderr}')
            r1 = subprocess.run([str(strong_exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertIn('pass: drawer_gamepad_nav behavioral', r1.stdout)

            # 2. SHELL_PORT (GAME_PLA) with NO runtime_gamepad_text_capture definition anywhere
            weak_m = tmp / 'probe_nav_weak.m'
            weak_exe = tmp / 'probe_nav_weak'
            weak_m.write_text(DRAWER_NAV_WEAK_SHELL_PORT_PROBE)
            cmd_weak = [
                *self._catalyst_base(), '-DGAME_PLA=1',
                '-I', str(IOS_SRC),
                str(IOS_SRC / 'drawer_gamepad_nav.m'), str(weak_m),
                '-framework', 'UIKit', '-framework', 'Foundation',
                '-framework', 'GameController', '-framework', 'QuartzCore', '-framework', 'CoreGraphics',
                '-o', str(weak_exe),
            ]
            b2 = subprocess.run(cmd_weak, capture_output=True, text=True, timeout=120)
            self.assertEqual(b2.returncode, 0, f'weak shell_port nav link failed:\n{b2.stderr}')
            r2 = subprocess.run([str(weak_exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertIn('pass: drawer_gamepad_nav weak shell_port', r2.stdout)

    def test_pla_ios_honors_text_capture_and_suppresses_drawer_input(self):
        """Regression for W3 R1 #6: GAME_PLA iOS gamepad.m implements strong runtime_gamepad_text_capture()
        so TOTKDrawerGamepadNav suppresses PLA gameplay input on frame 1 and waits for release on close."""
        pla_probe = textwrap.dedent(r"""
        #import <UIKit/UIKit.h>
        #import <GameController/GameController.h>
        #include <TargetConditionals.h>
        #include "runtime.h"
        #import "drawer_gamepad_nav.h"
        #include <assert.h>
        #include <stdio.h>
        #include <stdlib.h>

        #if !TARGET_OS_IPHONE
        #error "Expected TARGET_OS_IPHONE == 1 (Mac Catalyst probe)"
        #endif

        static uint64_t fakeNow = 1000000000ull;
        uint64_t runtime_now_ns(void) { return fakeNow; }
        void runtime_fail(const char *reason) { fprintf(stderr, "runtime_fail: %s\n", reason); abort(); }
        void runtime_feedback_attach(GCController *c) { (void)c; }
        void runtime_feedback_detach(GCController *c) { (void)c; }
        void runtime_feedback_quiet(void) {}
        void runtime_input_key(unsigned code, int down) { (void)code; (void)down; }

        #include "gamepad.m"

        int main(void) { @autoreleasepool {
            load_controller_map();
            RuntimeGamepadState out = {0};

            /* 1. Normal gameplay reads controller + touch input before drawer opens. */
            RuntimeGamepadState ts = {.connected = 1, .buttons = 1ull << 0, .lx = 24000, .ly = -16000, .rx = 8000, .ry = -8000};
            runtime_touch_pad_set(&ts);
            pthread_mutex_lock(&gamepadLock);
            gamepadState = (RuntimeGamepadState){.connected = 1, .buttons = 1ull << 1, .lx = -18000, .ly = 18000};
            pressedEdges = 1ull << 2;
            textPad = (RuntimeGamepadState){.connected = 1, .buttons = 1ull << 1, .lx = -18000, .ly = 18000};
            pthread_mutex_unlock(&gamepadLock);

            /* Open drawer via TOTKDrawerGamepadNav: overrides weak stub with PLA strong implementation. */
            UISwitch *sw = [UISwitch new];
            TOTKDrawerGamepadNav *nav = [[TOTKDrawerGamepadNav alloc] initWithControls:@[sw] onDismiss:nil];
            [nav start];
            assert(atomic_load(&textCapture) == 1);

            /* 2. Very first read after opening drawer leaks ZERO buttons or sticks! */
            runtime_gamepad_read(&out);
            assert(out.buttons == 0 && out.lx == 0 && out.ly == 0 && out.rx == 0 && out.ry == 0);

            /* 3. Drawer navigation presses (controller + touch) must not leak into PLA gameplay. */
            runtime_touch_pad_set(&ts);
            pthread_mutex_lock(&gamepadLock);
            textPad = (RuntimeGamepadState){.connected = 1, .buttons = 1ull << 0, .lx = 30000};
            gamepadState = (RuntimeGamepadState){.connected = 1, .buttons = 1ull << 0, .lx = 30000};
            pressedEdges = 1ull << 0;
            pthread_mutex_unlock(&gamepadLock);
            runtime_gamepad_read(&out);
            assert(out.buttons == 0 && out.lx == 0 && out.ly == 0 && out.rx == 0 && out.ry == 0);

            /* 4. Closing drawer waits for physical button release (textCapture == 2 -> 0). */
            [nav stop];
            assert(atomic_load(&textCapture) == 2);
            pthread_mutex_lock(&gamepadLock);
            textPad = (RuntimeGamepadState){.connected = 1, .buttons = 1ull << 1};
            gamepadState = (RuntimeGamepadState){.connected = 1, .buttons = 1ull << 1};
            pthread_mutex_unlock(&gamepadLock);
            runtime_gamepad_read(&out);
            assert(out.buttons == 0 && atomic_load(&textCapture) == 2);

            pthread_mutex_lock(&gamepadLock);
            textPad = (RuntimeGamepadState){.connected = 1};
            gamepadState = (RuntimeGamepadState){.connected = 1};
            pthread_mutex_unlock(&gamepadLock);
            runtime_gamepad_read(&out);
            assert(out.buttons == 0 && atomic_load(&textCapture) == 0);

            /* 5. After release, gameplay input resumes normally. */
            runtime_touch_pad_set(&ts);
            runtime_gamepad_read(&out);
            assert((out.buttons & 1ull) != 0 && out.lx == 24000);

            puts("pass: pla ios text_capture suppression");
            return 0;
        }}
        """)
        pla_dir = ROOT / 'games/pla/runtime'
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            probe_m = tmp / 'probe_pla_text_capture.m'
            exe = tmp / 'probe_pla_text_capture'
            probe_m.write_text(pla_probe)
            cmd = [
                *self._catalyst_base(), '-std=gnu11', '-DGAME_PLA=1',
                '-I', str(pla_dir), '-I', str(IOS_SRC),
                str(IOS_SRC / 'drawer_gamepad_nav.m'), str(probe_m),
                '-framework', 'UIKit', '-framework', 'Foundation',
                '-framework', 'GameController', '-framework', 'QuartzCore', '-framework', 'CoreGraphics',
                '-o', str(exe),
            ]
            build = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            self.assertEqual(build.returncode, 0, f'pla probe compile failed:\n{build.stderr}')
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('pass: pla ios text_capture suppression', run.stdout)


if __name__ == '__main__':
    unittest.main()
