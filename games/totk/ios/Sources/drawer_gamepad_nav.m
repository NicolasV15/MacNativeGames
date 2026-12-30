#import "drawer_gamepad_nav.h"
#import "port_features.h"
#import <GameController/GameController.h>
#import <QuartzCore/QuartzCore.h>
#include <math.h>

/* Weak fallback so SHELL_PORT targets that do not compile runtime_gamepad_text_capture (e.g. PLA)
   still link with zero undefined symbols, while Zelda and ports with gamepad.m override strongly. */
void runtime_gamepad_text_capture(int on);
__attribute__((weak)) void runtime_gamepad_text_capture(int on) { (void)on; }

typedef NS_ENUM(NSInteger, TOTKNavDir) {
    TOTKNavDirNone = 0,
    TOTKNavDirUp,
    TOTKNavDirDown,
    TOTKNavDirLeft,
    TOTKNavDirRight,
};

static const NSTimeInterval kNavPollIntervalSec = 1.0 / 30.0;
static const NSTimeInterval kNavInitialDebounceSec = 0.35;
static const NSTimeInterval kNavRepeatIntervalSec = 0.12;
static const float kNavStickThreshold = 0.5f;

static void nav_scroll_to_view(UIView *v) {
    UIView *s = v.superview;
    while (s && ![s isKindOfClass:UIScrollView.class]) s = s.superview;
    if (s) [(UIScrollView *)s scrollRectToVisible:[v convertRect:CGRectInset(v.bounds, 0, -24) toView:s] animated:YES];
}

static BOOL nav_control_focusable(UIControl *c) {
    return c != nil && !c.hidden && c.enabled;
}

@implementation TOTKDrawerGamepadNav {
    NSArray<UIControl *> *_controls;
    void (^_onDismiss)(void);
    dispatch_source_t _pollTimer;
    NSInteger _focusedIndex;
    BOOL _active;
    BOOL _inputBlocked;
    TOTKNavDir _heldDir;
    NSTimeInterval _nextRepeatAt;
    BOOL _prevA;
    BOOL _prevB;
}

- (instancetype)initWithControls:(NSArray<UIControl *> *)controls
                       onDismiss:(nullable void (^)(void))onDismiss {
    if (!(self = [super init])) return nil;
    _controls = [controls copy] ?: @[];
    _onDismiss = [onDismiss copy];
    _sliderStepFraction = 0.05f;
    _focusedIndex = [self firstFocusableIndex];
    return self;
}

- (void)dealloc {
    if (_pollTimer) {
        dispatch_source_cancel(_pollTimer);
        _pollTimer = nil;
    }
    if (_inputBlocked) {
        _inputBlocked = NO;
        runtime_gamepad_text_capture(0);
    }
}

- (NSInteger)focusedIndex { return _focusedIndex; }
- (BOOL)isActive { return _active; }

- (NSInteger)firstFocusableIndex {
    for (NSUInteger i = 0; i < _controls.count; i++) {
        if (nav_control_focusable(_controls[i])) return (NSInteger)i;
    }
    return _controls.count > 0 ? 0 : NSNotFound;
}

- (void)start {
    if (_active) return;
    _active = YES;
    _inputBlocked = YES;
    runtime_gamepad_text_capture(1);

    GCExtendedGamepad *g = GCController.current.extendedGamepad ?: GCController.controllers.firstObject.extendedGamepad;
    _heldDir = TOTKNavDirNone;
    _nextRepeatAt = 0;
    _prevA = g ? g.buttonA.isPressed : NO;
    _prevB = g ? g.buttonB.isPressed : NO;

    if (_focusedIndex == NSNotFound || _focusedIndex < 0 || _focusedIndex >= (NSInteger)_controls.count ||
        !nav_control_focusable(_controls[(NSUInteger)_focusedIndex])) {
        _focusedIndex = [self firstFocusableIndex];
    }
    [self refreshFocus];

    __weak TOTKDrawerGamepadNav *weakSelf = self;
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    uint64_t intervalNs = (uint64_t)(kNavPollIntervalSec * (double)NSEC_PER_SEC);
    dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)intervalNs), intervalNs, 5 * NSEC_PER_MSEC);
    dispatch_source_set_event_handler(timer, ^{
        [weakSelf pollController];
    });
    _pollTimer = timer;
    dispatch_resume(timer);
}

- (void)stop {
    [self stopReleasingInput:YES];
}

- (void)stopKeepingInputCapture {
    [self stopReleasingInput:NO];
}

- (void)stopReleasingInput:(BOOL)releaseInput {
    if (_pollTimer) {
        dispatch_source_cancel(_pollTimer);
        _pollTimer = nil;
    }
    [self clearHighlights];
    _active = NO;
    _heldDir = TOTKNavDirNone;
    _nextRepeatAt = 0;
    _prevA = NO;
    _prevB = NO;
    if (_inputBlocked) {
        _inputBlocked = NO;
        if (releaseInput) runtime_gamepad_text_capture(0);
    }
}

- (void)updateControls:(NSArray<UIControl *> *)controls {
    [self clearHighlights];
    _controls = [controls copy] ?: @[];
    if (_focusedIndex == NSNotFound || _focusedIndex < 0 || _focusedIndex >= (NSInteger)_controls.count ||
        !nav_control_focusable(_controls[(NSUInteger)_focusedIndex])) {
        _focusedIndex = [self firstFocusableIndex];
    }
    if (_active) [self refreshFocus];
}

- (void)clearHighlights {
    for (UIControl *c in _controls) {
        c.layer.borderWidth = 0.0;
    }
}

- (void)refreshFocus {
    if (!_active) return;
    CGColorRef ring = [UIColor colorWithRed:0.10 green:0.63 blue:1.0 alpha:1.0].CGColor;
    for (NSUInteger i = 0; i < _controls.count; i++) {
        UIControl *c = _controls[i];
        BOOL focused = ((NSInteger)i == _focusedIndex) && nav_control_focusable(c);
        c.layer.borderWidth = focused ? 2.0 : 0.0;
        if (focused) {
            c.layer.borderColor = ring;
            if (c.layer.cornerRadius <= 0.0) {
                c.layer.cornerRadius = [c isKindOfClass:UISwitch.class] ? 16.0 : 9.0;
            }
        }
    }
    if (_focusedIndex != NSNotFound && _focusedIndex >= 0 && _focusedIndex < (NSInteger)_controls.count) {
        nav_scroll_to_view(_controls[(NSUInteger)_focusedIndex]);
    }
}

- (void)moveFocusBy:(NSInteger)delta {
    if (_controls.count == 0 || delta == 0) return;
    NSInteger start = _focusedIndex;
    if (start == NSNotFound || start < 0 || start >= (NSInteger)_controls.count) {
        _focusedIndex = [self firstFocusableIndex];
        [self refreshFocus];
        return;
    }
    NSInteger idx = start + delta;
    while (idx >= 0 && idx < (NSInteger)_controls.count) {
        if (nav_control_focusable(_controls[(NSUInteger)idx])) {
            _focusedIndex = idx;
            [self refreshFocus];
            return;
        }
        idx += delta;
    }
}

- (void)adjustFocusedBy:(NSInteger)delta {
    if (_focusedIndex == NSNotFound || _focusedIndex < 0 || _focusedIndex >= (NSInteger)_controls.count) return;
    UIControl *control = _controls[(NSUInteger)_focusedIndex];
    if (!nav_control_focusable(control)) return;

    if ([control isKindOfClass:UISegmentedControl.class]) {
        UISegmentedControl *seg = (UISegmentedControl *)control;
        NSInteger count = (NSInteger)seg.numberOfSegments;
        if (count <= 0) return;
        NSInteger cur = seg.selectedSegmentIndex;
        if (cur == UISegmentedControlNoSegment) cur = delta > 0 ? -1 : count;
        NSInteger next = cur + delta;
        while (next >= 0 && next < count && ![seg isEnabledForSegmentAtIndex:(NSUInteger)next]) {
            next += delta;
        }
        if (next >= 0 && next < count && next != seg.selectedSegmentIndex) {
            seg.selectedSegmentIndex = next;
            [seg sendActionsForControlEvents:UIControlEventValueChanged];
        }
    } else if ([control isKindOfClass:UISlider.class]) {
        UISlider *slider = (UISlider *)control;
        float span = slider.maximumValue - slider.minimumValue;
        float frac = (_sliderStepFraction > 0.0f && _sliderStepFraction <= 1.0f) ? _sliderStepFraction : 0.05f;
        float step = span * frac;
        if (step <= 0.0f) return;
        float next = fminf(slider.maximumValue, fmaxf(slider.minimumValue, slider.value + (float)delta * step));
        if (fabsf(next - slider.value) > 1e-6f) {
            slider.value = next;
            [slider sendActionsForControlEvents:UIControlEventValueChanged];
        }
    } else if ([control isKindOfClass:UISwitch.class]) {
        UISwitch *sw = (UISwitch *)control;
        BOOL want = delta > 0;
        if (sw.isOn != want) {
            [sw setOn:want animated:YES];
            [sw sendActionsForControlEvents:UIControlEventValueChanged];
        }
    }
}

- (void)activateFocused {
    if (_focusedIndex == NSNotFound || _focusedIndex < 0 || _focusedIndex >= (NSInteger)_controls.count) return;
    UIControl *control = _controls[(NSUInteger)_focusedIndex];
    if (!nav_control_focusable(control)) return;

    if ([control isKindOfClass:UISwitch.class]) {
        UISwitch *sw = (UISwitch *)control;
        [sw setOn:!sw.isOn animated:YES];
        [sw sendActionsForControlEvents:UIControlEventValueChanged];
    } else if ([control isKindOfClass:UIButton.class]) {
        UIButton *btn = (UIButton *)control;
        UIControlEvents events = btn.allControlEvents;
        BOOL fired = NO;
        if (events & UIControlEventTouchUpInside) {
            [btn sendActionsForControlEvents:UIControlEventTouchUpInside];
            fired = YES;
        }
        if (events & UIControlEventPrimaryActionTriggered) {
            [btn sendActionsForControlEvents:UIControlEventPrimaryActionTriggered];
            fired = YES;
        }
        if (!fired) {
            [btn sendActionsForControlEvents:UIControlEventTouchUpInside];
        }
    }
}

- (void)dismiss {
    void (^cb)(void) = _onDismiss;
    [self stop];
    if (cb) cb();
}

- (void)handleInputUp:(BOOL)up
                 down:(BOOL)down
                 left:(BOOL)left
                right:(BOOL)right
              buttonA:(BOOL)buttonA
              buttonB:(BOOL)buttonB
            timestamp:(NSTimeInterval)now {
    if (!_active) return;

    BOOL aEdge = buttonA && !_prevA;
    BOOL bEdge = buttonB && !_prevB;
    _prevA = buttonA;
    _prevB = buttonB;

    if (bEdge) {
        [self dismiss];
        return;
    }

    TOTKNavDir dir = TOTKNavDirNone;
    if (up && !down) dir = TOTKNavDirUp;
    else if (down && !up) dir = TOTKNavDirDown;
    else if (left && !right) dir = TOTKNavDirLeft;
    else if (right && !left) dir = TOTKNavDirRight;

    if (dir == TOTKNavDirNone) {
        _heldDir = TOTKNavDirNone;
        _nextRepeatAt = 0;
    } else if (dir != _heldDir) {
        _heldDir = dir;
        _nextRepeatAt = now + kNavInitialDebounceSec;
        [self applyDirection:dir];
    } else if (now >= _nextRepeatAt) {
        _nextRepeatAt = now + kNavRepeatIntervalSec;
        [self applyDirection:dir];
    }

    if (aEdge && _active) {
        [self activateFocused];
    }
}

- (void)applyDirection:(TOTKNavDir)dir {
    switch (dir) {
        case TOTKNavDirUp:    [self moveFocusBy:-1]; break;
        case TOTKNavDirDown:  [self moveFocusBy:1]; break;
        case TOTKNavDirLeft:  [self adjustFocusedBy:-1]; break;
        case TOTKNavDirRight: [self adjustFocusedBy:1]; break;
        case TOTKNavDirNone:  break;
    }
}

- (void)pollController {
    if (!_active) return;
    GCExtendedGamepad *g = GCController.current.extendedGamepad ?: GCController.controllers.firstObject.extendedGamepad;
    if (!g) {
        _heldDir = TOTKNavDirNone;
        _nextRepeatAt = 0;
        _prevA = NO;
        _prevB = NO;
        return;
    }
    float x = g.leftThumbstick.xAxis.value;
    float y = g.leftThumbstick.yAxis.value;
    BOOL up = g.dpad.up.isPressed || y > kNavStickThreshold;
    BOOL down = g.dpad.down.isPressed || y < -kNavStickThreshold;
    BOOL left = g.dpad.left.isPressed || x < -kNavStickThreshold;
    BOOL right = g.dpad.right.isPressed || x > kNavStickThreshold;
    [self handleInputUp:up
                   down:down
                   left:left
                  right:right
                buttonA:g.buttonA.isPressed
                buttonB:g.buttonB.isPressed
              timestamp:CACurrentMediaTime()];
}

@end
