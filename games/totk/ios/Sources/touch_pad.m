#import "touch_pad.h"
#include "port_features.h"
#import "device_motion.h"
#import <GameController/GameController.h>
#include <math.h>
#include <stdlib.h>
#include "runtime.h"
#include "settings_map.h"
void runtime_settings_toggle(void);
#if !SHELL_PORT
int nvn_fps_lock(void);
void nvn_fps_lock_set(int fps);
int front_display_link_hz(void);
void runtime_ios_sync_link_hz(void);
void mtl_mfx_interp_set(int mode);
void mtl_present_hz_refresh(void);
BOOL totk_ios_present_hz_external(void);

static int touch_current_fps(void) {
    if (runtime_phone_fps() == 30) return 30;
    int lock = nvn_fps_lock();
    if (lock > 0) return lock;
    int link = front_display_link_hz();
    return link > 60 ? link : 60;
}
#endif

/* Layout inside the safe area (clear of the iPhone's notch, rounded corners and home indicator), like a Switch
   controller: ZL/L and R/ZR along the top with − and + between them, and two columns mirroring each other: on the left
   the d-pad above the left stick, on the right A/B/X/Y above the camera stick. Each stick is drawn at its resting place
   until a finger takes it; the sticks sit a little toward the middle. L3 / R3 (stick press) are in the bottom corners,
   under ZL / ZR.
   A touch that misses every button is a stick, centred where the finger went down: the left stick on the left half,
   the camera (right stick) on the right half. Bits are the Npad buttons. While a game controller is connected the layer
   is hidden; a touch shows it and works as usual, and it hides again 3 seconds after the last finger lifts.
   Between − and + a smaller button shows the frame rate the game is held to; a tap switches it at once. In Tears of
   the Kingdom and Breath of the Wild it holds for this session only: the picture profile is the choice that stays
   (user 2026-11-17). Bananza and Pokopia save it in their frame-rate row (TOTK_PHONE_FPS) for the next start. */
typedef struct { CGPoint at; uint64_t bit; NSString *label; CGFloat size; } TouchButton;
enum { kButtonCount = 16 };
enum { kTouchLayoutDefault = 0, kTouchLayoutCompact = 1, kTouchLayoutEdge = 2 };
static const CGFloat kButtonSize = 46;
static const NSTimeInterval kHideAfter = 3;   // seconds after the last finger lifts, with a controller connected
static const CGFloat kFpsButtonSize __unused = 34;   // no frame-rate button in a port (SHELL_PORT)
static const CGFloat kMenuButtonSize = 34;   // compact quick-settings gear button in the top row
static const CGFloat kPressedAlpha = .7, kPressedScale = .9;   // a held button: its fill, and its size against the resting one
static const CGFloat kDefaultOpacity = .32, kMinOpacity = .15, kMaxOpacity = .90;
static const CGFloat kDefaultScale = 1.0, kMinScale = .75, kMaxScale = 1.35;
static NSString *const kTouchConfigChangedNotification = @"TOTKTouchPadConfigDidChange";

static CGFloat touch_read_float(const char *envName, NSString *defaultsKey, CGFloat fallback, CGFloat lo, CGFloat hi) {
    const char *env = getenv(envName);
    double v = fallback;
    BOOL valid = NO;
    if (env && *env) {
        char *end = NULL;
        double parsed = strtod(env, &end);
        if (end && end != env && isfinite(parsed)) { v = parsed; valid = YES; }
    }
    if (!valid) {
        id saved = [NSUserDefaults.standardUserDefaults objectForKey:defaultsKey];
        if ([saved isKindOfClass:NSNumber.class]) {
            double parsed = [saved doubleValue];
            if (isfinite(parsed)) { v = parsed; valid = YES; }
        } else if ([saved isKindOfClass:NSString.class] && [saved length]) {
            char *end = NULL;
            double parsed = strtod([saved UTF8String], &end);
            if (end && end != [saved UTF8String] && isfinite(parsed)) { v = parsed; valid = YES; }
        }
    }
    if (!valid) return fallback;
    if (v < lo) v = lo;
    if (v > hi) v = hi;
    return (CGFloat)v;
}

static int touch_read_layout(void) {
    const char *env = getenv("TOTK_TOUCH_LAYOUT");
    NSString *s = (env && *env) ? @(env) : [NSUserDefaults.standardUserDefaults stringForKey:@"TOTK_TOUCH_LAYOUT"];
    if ([s isEqualToString:@"compact"]) return kTouchLayoutCompact;
    if ([s isEqualToString:@"edge"]) return kTouchLayoutEdge;
    return kTouchLayoutDefault;
}

static BOOL touch_read_hidden(void) {
    const char *env = getenv("TOTK_TOUCH_HIDDEN");
    if (env && *env) return strcmp(env, "0") != 0;
    return [NSUserDefaults.standardUserDefaults boolForKey:@"TOTK_TOUCH_HIDDEN"];
}

@implementation TOTKTouchPad {
    NSMapTable<UITouch *, NSValue *> *points;
    NSMapTable<UITouch *, NSValue *> *leftOrigins;    // where each left-stick touch went down
    NSMapTable<UITouch *, NSValue *> *rightOrigins;   // the same for the camera stick
    BOOL gamepad, concealed, touchHidden;             // a controller is connected; concealed for it; hidden via quick drawer
    CGFloat touchOpacity, touchScale;                 // customizable TOTK_TOUCH_OPACITY (0.15..0.90) & TOTK_TOUCH_SCALE (0.75..1.35)
    int touchLayout;                                  // TOTK_TOUCH_LAYOUT: default / compact / edge
    uint64_t held;                                    // the buttons a finger holds now: drawn pressed (user 2026-11-21: "点击 屏幕 按钮 没有 按下效果")
    NSTimer *hideTimer;
}

- (void)reloadConfig {
    touchOpacity = touch_read_float("TOTK_TOUCH_OPACITY", @"TOTK_TOUCH_OPACITY", kDefaultOpacity, kMinOpacity, kMaxOpacity);
    touchScale = touch_read_float("TOTK_TOUCH_SCALE", @"TOTK_TOUCH_SCALE", kDefaultScale, kMinScale, kMaxScale);
    touchLayout = touch_read_layout();
    BOOL nowHidden = touch_read_hidden();
    if (nowHidden && !touchHidden) {
        [points removeAllObjects]; [leftOrigins removeAllObjects]; [rightOrigins removeAllObjects];
        [self updateState];
    }
    touchHidden = nowHidden;
    [self setNeedsDisplay];
}

- (void)configChanged:(NSNotification *)note {
    (void)note;
    if (NSThread.isMainThread) [self reloadConfig];
    else dispatch_async(dispatch_get_main_queue(), ^{ [self reloadConfig]; });
}

- (instancetype)initWithFrame:(CGRect)frame {
    if ((self = [super initWithFrame:frame])) {
        self.multipleTouchEnabled = YES; self.backgroundColor = UIColor.clearColor; self.contentMode = UIViewContentModeRedraw;
        points = [NSMapTable strongToStrongObjectsMapTable];
        leftOrigins = [NSMapTable strongToStrongObjectsMapTable];
        rightOrigins = [NSMapTable strongToStrongObjectsMapTable];
        [self reloadConfig];
        NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
        [center addObserver:self selector:@selector(controllersChanged:) name:GCControllerDidConnectNotification object:nil];
        [center addObserver:self selector:@selector(controllersChanged:) name:GCControllerDidDisconnectNotification object:nil];
        [center addObserver:self selector:@selector(controllersChanged:) name:GCKeyboardDidConnectNotification object:nil];
        [center addObserver:self selector:@selector(controllersChanged:) name:GCKeyboardDidDisconnectNotification object:nil];
        [center addObserver:self selector:@selector(configChanged:) name:kTouchConfigChangedNotification object:nil];
        [center addObserver:self selector:@selector(configChanged:) name:NSUserDefaultsDidChangeNotification object:nil];
        [self controllersChanged:nil];
    }
    return self;
}

- (void)dealloc {
    [hideTimer invalidate];
    [NSNotificationCenter.defaultCenter removeObserver:self];
}

- (void)controllersChanged:(NSNotification *)note {
    BOOL connected = NO;
    for (GCController *controller in GCController.controllers)
        if (controller.extendedGamepad && !([note.name isEqualToString:GCControllerDidDisconnectNotification] && controller == note.object)) connected = YES;
    /* A connect notification carries the keyboard itself; coalescedKeyboard is the one that stays. A disconnect's object
       is already gone, so ask for the remaining keyboard instead. */
    GCKeyboard *keyboard = [note.name isEqualToString:GCKeyboardDidConnectNotification] && [note.object isKindOfClass:GCKeyboard.class]
                         ? note.object : GCKeyboard.coalescedKeyboard;
    const char *keyboardMode = getenv("TOTK_KEYBOARD");
    /* The pane's switch arrives as "1"/"0" (the generic dispatch in main.m); "off" is the older spelling. */
    BOOL keyboardOn = !(keyboardMode && (!strcmp(keyboardMode, "off") || !strcmp(keyboardMode, "0"))) && keyboard != nil;
    const char *touchWithKeyboard = getenv("TOTK_TOUCH_WITH_KEYBOARD");
    BOOL keepTouch = touchWithKeyboard && !strcmp(touchWithKeyboard, "1");
    BOOL hidden = connected || (keyboardOn && !keepTouch);
    /* coalescedKeyboard can still name the departing keyboard when the notification arrives; look again when the
       system has settled, so the touch layer cannot stay hidden with no keyboard attached. */
    if ([note.name isEqualToString:GCKeyboardDidDisconnectNotification])
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self controllersChanged:nil];
        });
    if (hidden == gamepad) return;
    gamepad = hidden; [hideTimer invalidate]; hideTimer = nil;
    if (gamepad) [self conceal]; else { concealed = NO; [self setNeedsDisplay]; }
}

- (void)conceal {
    concealed = YES;
    // Fingers on the screen when it hides would otherwise hold their buttons and sticks.
    [points removeAllObjects]; [leftOrigins removeAllObjects]; [rightOrigins removeAllObjects]; [self updateState];
}

- (void)hideLater {
    [hideTimer invalidate]; hideTimer = nil;
    if (!gamepad || points.count) return;
    __weak TOTKTouchPad *weakSelf = self;
    hideTimer = [NSTimer scheduledTimerWithTimeInterval:kHideAfter repeats:NO block:^(NSTimer *timer) {
        (void)timer; TOTKTouchPad *pad = weakSelf; if (pad) [pad concealIfIdle];
    }];
}
- (void)concealIfIdle { if (gamepad && !points.count) [self conceal]; }

- (CGRect)area { return UIEdgeInsetsInsetRect(self.bounds, self.safeAreaInsets); }
- (CGFloat)scaledButtonSize { return kButtonSize * touchScale; }
- (CGFloat)stickRadius {
    CGFloat base = MIN(70, self.area.size.height * .16) * touchScale;
    if (touchLayout == kTouchLayoutCompact) base *= .90;
    return base;
}
/* Distance between the centre of a button diamond (A/B/X/Y, the d-pad) and each of its buttons. */
- (CGFloat)diamond {
    CGFloat base = MIN(52, self.area.size.height * .14) * touchScale;
    if (touchLayout == kTouchLayoutCompact) base *= .86;
    return base;
}
- (CGFloat)hitRadius { return MIN(36 * touchScale, self.diamond * .68); }
/* How far the two columns sit inside the safe area: 14% of its width. On an iPhone they move halfway from there toward
   the screen edge, so the gap between the screen edge and the d-pad or A/B/X/Y is half as wide (the user's choice,
   2026-10-19; about 38 points on an iPhone 14, clear of the notch); the stick rings stay inside the safe area. */
- (CGFloat)columnInset {
    CGFloat full = self.area.size.width * .14;
    CGFloat bsz = self.scaledButtonSize;
    CGFloat inset;
    /* On an iPad both columns, and the sticks with them (restingStick), sit one stick radius further out (the user,
       2026-11-03: "往两边 靠一点 一个半径 距离"; 165 -> 95 points on an 11-inch iPad), keeping the outer button clear
       of the edge on a smaller one. */
    if (self.traitCollection.userInterfaceIdiom != UIUserInterfaceIdiomPhone)
        inset = MAX(full - self.stickRadius, self.diamond + bsz / 2 + 12);
    else {
        CGFloat side = MAX(self.safeAreaInsets.left, self.safeAreaInsets.right), edgeGap = side + full - (self.diamond + bsz / 2);
        inset = MAX(full - edgeGap / 2, self.stickRadius + 4);
    }
    if (touchLayout == kTouchLayoutCompact) inset *= 1.12;
    else if (touchLayout == kTouchLayoutEdge) inset = MAX(inset * .76, self.diamond + bsz / 2 + 6);
    return inset;
}
/* The shoulder buttons move outward the same way on an iPhone: the gap between the screen edge and ZL / ZR is halved,
   and L / R move with them. */
- (CGFloat)shoulderShift {
    if (self.traitCollection.userInterfaceIdiom != UIUserInterfaceIdiomPhone) return 0;
    CGFloat side = MAX(self.safeAreaInsets.left, self.safeAreaInsets.right);
    return (side + self.area.size.width * .05 - self.scaledButtonSize / 2) / 2;
}
/* The top row (ZL L − frame-rate + gear R ZR): on an iPad the buttons' top edge one button (46 points) below the screen's
   top edge (the user, 2026-11-03: "最上面 所有按钮 往上", "46点"; their centre 96 -> 69 points on an 11-inch iPad),
   never above the safe area; on an iPhone 12% down the safe area, as before. */
- (CGFloat)topRow {
    CGRect a = self.area;
    CGFloat bsz = self.scaledButtonSize;
    if (self.traitCollection.userInterfaceIdiom == UIUserInterfaceIdiomPhone) return CGRectGetMinY(a) + a.size.height * .12;
    return MAX(CGRectGetMinY(self.bounds) + bsz * 1.5, CGRectGetMinY(a) + bsz / 2);
}
/* L3 / R3 in the bottom corners: on an iPad 46 points lower (the user, 2026-11-03: "l3 r3 往下 46点"), their bottom
   edge one button above the screen's bottom edge as the top row's top edge is below its top (centre 704 -> 751 on an
   11-inch iPad), never below the safe area; on an iPhone 88% down the safe area, as before. */
- (CGFloat)bottomRow {
    CGRect a = self.area;
    CGFloat bsz = self.scaledButtonSize;
    if (self.traitCollection.userInterfaceIdiom == UIUserInterfaceIdiomPhone) return CGRectGetMinY(a) + a.size.height * .88;
    return MIN(CGRectGetMaxY(self.bounds) - bsz * 1.5, CGRectGetMaxY(a) - bsz / 2);
}
- (CGPoint)restingStick:(BOOL)right {
    CGRect a = self.area; CGFloat inset = self.columnInset + self.stickRadius * 1.9;
    /* On an iPad the sticks rest another 90 points toward the edge (the user, 2026-11-03: "两个虚拟摇杆 靠近边缘 90点";
       centre 228 -> 138 points from the edge on an 11-inch iPad), the ring kept on the screen. */
    if (self.traitCollection.userInterfaceIdiom != UIUserInterfaceIdiomPhone) inset = MAX(inset - 90, self.stickRadius + 12);
    if (touchLayout == kTouchLayoutCompact) inset = MAX(inset * 1.08, self.stickRadius + 12);
    else if (touchLayout == kTouchLayoutEdge) inset = MAX(inset * .78, self.stickRadius + 8);
    CGFloat lower = self.traitCollection.userInterfaceIdiom == UIUserInterfaceIdiomPhone ? 0 : 10;   // iPad: 10 points lower (the user, 2026-11-03)
    return CGPointMake(right ? CGRectGetMaxX(a) - inset : CGRectGetMinX(a) + inset, CGRectGetMinY(a) + a.size.height * .80 + lower);
}

- (void)buttons:(TouchButton *)b {
    CGRect a = self.area; CGFloat x = CGRectGetMinX(a), y = CGRectGetMinY(a), w = a.size.width, h = a.size.height, d = self.diamond;
    CGFloat top = self.topRow, bottom = self.bottomRow, bsz = self.scaledButtonSize;
    CGFloat inset = self.columnInset, shift = self.shoulderShift;
    /* On an iPad the d-pad and A/B/X/Y sit 150 points lower (the user, 2026-11-03: "左边方向键、右边 ABXY ... 往下移 150 点";
       centre 336 -> 486 on an 11-inch iPad, the lowest button's edge still above the stick ring). */
    CGFloat mid = y + h * .42 + (self.traitCollection.userInterfaceIdiom == UIUserInterfaceIdiomPhone ? 0 : 150);
    CGPoint face = CGPointMake(x + w - inset, mid), pad = CGPointMake(x + inset, mid);
    TouchButton all[kButtonCount] = {
        {{face.x + d, face.y}, 1, @"A", bsz}, {{face.x, face.y + d}, 2, @"B", bsz}, {{face.x, face.y - d}, 4, @"X", bsz}, {{face.x - d, face.y}, 8, @"Y", bsz},
        {{x + w * .05 - shift, top}, 256, @"ZL", bsz}, {{x + w * .16 - shift, top}, 64, @"L", bsz}, {{x + w * .84 + shift, top}, 128, @"R", bsz}, {{x + w * .95 + shift, top}, 512, @"ZR", bsz},
        {{x + w * .40, top}, 2048, @"−", bsz}, {{x + w * .60, top}, 1024, @"+", bsz},
        {{pad.x - d, pad.y}, 4096, @"◀", bsz}, {{pad.x, pad.y - d}, 8192, @"▲", bsz}, {{pad.x + d, pad.y}, 16384, @"▶", bsz}, {{pad.x, pad.y + d}, 32768, @"▼", bsz},
        {{x + w * .05 - shift, bottom}, 16, @"L3", bsz}, {{x + w * .95 + shift, bottom}, 32, @"R3", bsz}};
    for (int i = 0; i < kButtonCount; i++) b[i] = all[i];
}

- (CGPoint)fpsButton { return CGPointMake(CGRectGetMidX(self.area), self.topRow); }   // in the top row
- (CGPoint)menuButton {
    CGRect a = self.area;
    return CGPointMake(CGRectGetMinX(a) + a.size.width * .72, self.topRow);   // clear of + (.60) and R (.84)
}
- (BOOL)menuButtonAt:(CGPoint)p {
    CGPoint m = self.menuButton; return hypot(p.x - m.x, p.y - m.y) < kMenuButtonSize * .75;
}
- (BOOL)fpsButtonAt:(CGPoint)p {
#if SHELL_PORT   // a port's frame rate is chosen before it starts (Animal Crossing) or is the game's own (Super Mario Odyssey); Animal Crossing's frame rate is chosen before it starts (its 60 FPS text is mapped then; loader.c): no button
    (void)p; return NO;
#else
    CGPoint f = self.fpsButton; return hypot(p.x - f.x, p.y - f.y) < kFpsButtonSize * .75;
#endif
}
- (void)switchFrameRate {
#if !SHELL_PORT
    int link = front_display_link_hz();
    int cur = touch_current_fps();
    int fps = link >= 120
        ? (cur == 30 ? 40 : cur == 40 ? 60 : cur == 60 ? 120 : 30)
        : totk_frame_button_target(cur == 30);
    unsetenv("TOTK_MFX");
    mtl_mfx_interp_set(0);
    if (!totk_ios_present_hz_external()) unsetenv("DM_PRESENT_HZ");
    if (fps == 30) {
        unsetenv("TOTK_FPS_LOCK");
        nvn_fps_lock_set(0);
        runtime_phone_fps_set(30);
    } else if (fps == 40 || (fps == 60 && link >= 120)) {
        char buf[16];
        snprintf(buf, sizeof buf, "%d", fps);
        setenv("TOTK_FPS_LOCK", buf, 1);
        if (fps == 40) setenv("TOTK_IOS_MAX_HZ", "120", 1);
        runtime_phone_fps_set(60);
        nvn_fps_lock_set(fps);
    } else {
        unsetenv("TOTK_FPS_LOCK");
        if (fps == 120) setenv("TOTK_IOS_MAX_HZ", "120", 1);
        nvn_fps_lock_set(0);
        runtime_phone_fps_set(60);
    }
    runtime_ios_sync_link_hz();
    mtl_present_hz_refresh();
#ifdef GAME_NS2
#if !defined(GAME_TOTK2) && !defined(GAME_BOTW2)
    [NSUserDefaults.standardUserDefaults setObject:fps == 30 ? @"30" : @"60" forKey:@"TOTK_PHONE_FPS"];
#endif
#endif
    [self setNeedsDisplay];
#endif
}

- (uint64_t)buttonAt:(CGPoint)p {
    TouchButton b[kButtonCount]; [self buttons:b]; CGFloat hit = self.hitRadius; uint64_t bits = 0;
    for (int i = 0; i < kButtonCount; i++) if (hypot(p.x - b[i].at.x, p.y - b[i].at.y) < MIN(hit, b[i].size * .75)) bits |= b[i].bit;
    return bits;
}

static void stick_axes(CGPoint from, CGPoint to, CGFloat radius, int32_t *x, int32_t *y) {
    CGFloat dx = to.x - from.x, dy = from.y - to.y, dist = hypot(dx, dy);
    if (dist > radius) { dx *= radius / dist; dy *= radius / dist; }
    *x = (int32_t)(dx / radius * 32767); *y = (int32_t)(dy / radius * 32767);
}

- (void)updateState {
    RuntimeGamepadState s = {.connected = 1}; CGFloat radius = self.stickRadius;
    for (UITouch *t in points.keyEnumerator) {
        CGPoint p = [points objectForKey:t].CGPointValue; NSValue *left = [leftOrigins objectForKey:t], *right = [rightOrigins objectForKey:t];
        if (left) stick_axes(left.CGPointValue, p, radius, &s.lx, &s.ly);
        else if (right) stick_axes(right.CGPointValue, p, radius, &s.rx, &s.ry);
        else s.buttons |= [self buttonAt:p];
    }
    held = s.buttons; runtime_touch_pad_set(&s); [self setNeedsDisplay];
}

- (void)touchesBegan:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    (void)event; concealed = NO; [hideTimer invalidate]; hideTimer = nil;
    totk_device_motion_note_touch();   // a finger on the screen takes the aiming from a controller's gyro (phone_motion.m)
    for (UITouch *t in touches) {
        CGPoint p = [t locationInView:self];
        if ([self menuButtonAt:p]) { runtime_settings_toggle(); continue; }   // opens quick settings drawer; disturbs no Npad hitbox
        if (touchHidden) continue;
        if ([self fpsButtonAt:p]) { [self switchFrameRate]; continue; }   // pressed no Npad button and moves no stick
        NSValue *v = [NSValue valueWithCGPoint:p]; [points setObject:v forKey:t];
        if ([self buttonAt:p]) continue;
        [(p.x < CGRectGetMidX(self.bounds) ? leftOrigins : rightOrigins) setObject:v forKey:t];
    }
    [self updateState];
}
- (void)touchesMoved:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    (void)event;
    for (UITouch *t in touches) {
        if (![points objectForKey:t]) continue;
        [points setObject:[NSValue valueWithCGPoint:[t locationInView:self]] forKey:t];
    }
    [self updateState];
}
- (void)touchesEnded:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    (void)event;
    for (UITouch *t in touches) { [points removeObjectForKey:t]; [leftOrigins removeObjectForKey:t]; [rightOrigins removeObjectForKey:t]; }
    [self updateState]; [self hideLater];
}
- (void)touchesCancelled:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event { [self touchesEnded:touches withEvent:event]; }
- (void)safeAreaInsetsDidChange { [super safeAreaInsetsDidChange]; [self setNeedsDisplay]; }

static void draw_stick(CGContextRef c, CGPoint o, CGPoint p, CGFloat r, CGFloat knobSize) {
    int32_t x, y; stick_axes(o, p, r, &x, &y); CGContextStrokeEllipseInRect(c, CGRectMake(o.x - r, o.y - r, 2 * r, 2 * r));
    CGPoint k = CGPointMake(o.x + x / 32767.0 * r, o.y - y / 32767.0 * r);
    CGRect knob = CGRectMake(k.x - knobSize / 2, k.y - knobSize / 2, knobSize, knobSize);
    CGContextFillEllipseInRect(c, knob); CGContextStrokeEllipseInRect(c, knob);
}

- (void)drawMenuButton:(CGContextRef)c ink:(UIColor *)ink fill:(CGColorRef)fill {
    CGPoint m = self.menuButton;
    CGRect box = CGRectMake(m.x - kMenuButtonSize / 2, m.y - kMenuButtonSize / 2, kMenuButtonSize, kMenuButtonSize);
    UIBezierPath *key = [UIBezierPath bezierPathWithRoundedRect:box cornerRadius:8];
    CGContextSetStrokeColorWithColor(c, ink.CGColor);
    CGContextSetFillColorWithColor(c, fill);
    [key fill]; [key stroke];
    UIImage *gear = [UIImage systemImageNamed:@"gearshape.fill"];
    if (gear) {
        UIImage *tinted = [gear imageWithTintColor:ink renderingMode:UIImageRenderingModeAlwaysOriginal];
        [tinted drawInRect:CGRectInset(box, 8, 8)];
    } else {
        NSDictionary *small = @{NSFontAttributeName: [UIFont systemFontOfSize:15 weight:UIFontWeightSemibold], NSForegroundColorAttributeName: ink};
        CGSize z = [@"⚙" sizeWithAttributes:small];
        [@"⚙" drawAtPoint:CGPointMake(m.x - z.width / 2, m.y - z.height / 2) withAttributes:small];
    }
}

- (void)drawRect:(CGRect)rect {
    (void)rect;
    if (concealed) return;
    CGContextRef c = UIGraphicsGetCurrentContext();
    UIColor *ink = [UIColor colorWithWhite:1 alpha:touchOpacity];
    // One fill for every button and knob, set before each fill: drawing a label leaves the context's fill colour at the
    // label's, which once made every button after A (the first drawn) brighter than A and the stick knobs.
    CGColorRef fill = ink.CGColor; CGContextSetStrokeColorWithColor(c, ink.CGColor); CGContextSetFillColorWithColor(c, fill); CGContextSetLineWidth(c, 2);
    if (touchHidden) {
        UIColor *subtle = [UIColor colorWithWhite:1 alpha:MIN(touchOpacity, .28)];
        [self drawMenuButton:c ink:subtle fill:subtle.CGColor];
        return;
    }
    CGFloat r = self.stickRadius, knobSize = self.scaledButtonSize;
    // Each stick is drawn where its finger went down, or at its resting place while idle.
    if (!leftOrigins.count) { CGPoint rest = [self restingStick:NO]; draw_stick(c, rest, rest, r, knobSize); }
    if (!rightOrigins.count) { CGPoint rest = [self restingStick:YES]; draw_stick(c, rest, rest, r, knobSize); }
    for (UITouch *t in leftOrigins.keyEnumerator) draw_stick(c, [leftOrigins objectForKey:t].CGPointValue, [points objectForKey:t].CGPointValue, r, knobSize);
    for (UITouch *t in rightOrigins.keyEnumerator) draw_stick(c, [rightOrigins objectForKey:t].CGPointValue, [points objectForKey:t].CGPointValue, r, knobSize);
    NSDictionary *attrs = @{NSFontAttributeName: [UIFont systemFontOfSize:MAX(11, 15 * touchScale) weight:UIFontWeightSemibold], NSForegroundColorAttributeName: ink};
    TouchButton b[kButtonCount]; [self buttons:b];
    // A held button is drawn pressed: lit (a brighter fill, its label dark on it) and a little smaller, as if pushed in.
    UIColor *lit = [UIColor colorWithWhite:1 alpha:MIN(.95, MAX(kPressedAlpha, touchOpacity + .25))];
    NSDictionary *litAttrs = @{NSFontAttributeName: attrs[NSFontAttributeName], NSForegroundColorAttributeName: [UIColor colorWithWhite:0 alpha:.75]};
    for (int i = 0; i < kButtonCount; i++) {
        BOOL down = (held & b[i].bit) != 0;
        CGFloat size = b[i].size * (down ? kPressedScale : 1); CGRect box = CGRectMake(b[i].at.x - size / 2, b[i].at.y - size / 2, size, size);
        // Fill and stroke set for each button: a label's drawing leaves both at its colour (a pressed button's dark one
        // ringed every button drawn after it, 2026-11-21).
        CGContextSetFillColorWithColor(c, down ? lit.CGColor : fill); CGContextSetStrokeColorWithColor(c, ink.CGColor);
        CGContextFillEllipseInRect(c, box); CGContextStrokeEllipseInRect(c, box);
        NSDictionary *a = down ? litAttrs : attrs;
        CGSize z = [b[i].label sizeWithAttributes:a]; [b[i].label drawAtPoint:CGPointMake(b[i].at.x - z.width / 2, b[i].at.y - z.height / 2) withAttributes:a];
    }
    CGContextSetStrokeColorWithColor(c, ink.CGColor); CGContextSetFillColorWithColor(c, fill);   // after the labels
#if !SHELL_PORT
    // The frame rate button: a smaller rounded square, its label the rate the game is held to now.
    CGPoint f = self.fpsButton; CGRect box = CGRectMake(f.x - kFpsButtonSize / 2, f.y - kFpsButtonSize / 2, kFpsButtonSize, kFpsButtonSize);
    UIBezierPath *key = [UIBezierPath bezierPathWithRoundedRect:box cornerRadius:8];
    CGContextSetFillColorWithColor(c, fill); [key fill]; [key stroke];
    int curFps = touch_current_fps();
    NSString *rate = [NSString stringWithFormat:@"%d", curFps];
    NSDictionary *small = @{NSFontAttributeName: [UIFont monospacedDigitSystemFontOfSize:(curFps >= 100 ? 11 : 13) weight:UIFontWeightSemibold], NSForegroundColorAttributeName: ink};
    CGSize z = [rate sizeWithAttributes:small]; [rate drawAtPoint:CGPointMake(f.x - z.width / 2, f.y - z.height / 2) withAttributes:small];
#endif
    [self drawMenuButton:c ink:ink fill:fill];
}
@end
