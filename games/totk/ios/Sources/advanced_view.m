#import "advanced_view.h"
#import <GameController/GameController.h>
#include <TargetConditionals.h>
#include "picture_settings.h"
#include "port_features.h"
#import "preflight_check.h"
#include "totk_ui_lang.h"
#include "fps_overlay.h"   /* the overlay modes (shared), as the Mac panel's "性能信息" row */
#include <stdlib.h>
#if defined(GAME_BOTW190) && !SHELL_PORT
#include "botw190_ios_cheats.h"
#endif
#if !SHELL_PORT && !TARGET_OS_VISION
#import <Metal/Metal.h>
#import <MetalFX/MetalFX.h>
#endif

static NSString *T(NSString *z, NSString *e) { return totk_ui_zh() ? z : e; }
#if defined(GAME_BOTW190) && !SHELL_PORT
static NSString *botw190_cheats_format(uint32_t mask) {
    (void)botw190_ios_cheat_sites;   /* table used by game_patches_botw.c */
    NSMutableArray<NSString *> *parts = [NSMutableArray arrayWithCapacity:4];
    if (mask & BOTW190_IOS_CHEAT_DURABILITY) [parts addObject:@"durability"];
    if (mask & BOTW190_IOS_CHEAT_INVINCIBLE) [parts addObject:@"invincible"];
    if (mask & BOTW190_IOS_CHEAT_STAMINA)    [parts addObject:@"stamina"];
    if (mask & BOTW190_IOS_CHEAT_ARROWS)     [parts addObject:@"arrows"];
    return [parts componentsJoinedByString:@","];
}
static uint32_t botw190_cheats_resolve(const char *env_val, const char *defaults_val, BOOL *env_override, BOOL *env_bad) {
    uint32_t mask = 0u;
    int bad = 0;
    if (env_val != NULL) {
        botw190_ios_cheats_parse_env(env_val, &mask, &bad);
        if (env_override) *env_override = YES;
        if (env_bad) *env_bad = (bad != 0);
        return mask;
    }
    botw190_ios_cheats_parse_env(defaults_val, &mask, &bad);
    if (env_override) *env_override = NO;
    if (env_bad) *env_bad = NO;
    return mask;
}
#endif
#if defined(GAME_TOTK2) || defined(GAME_BOTW2)
static const unsigned SCENE_WIDTHS[] = {0, 2560, 1920, 1600, 1280, 960, 800, 640};   /* 0: automatic */
#else
static const unsigned SCENE_WIDTHS[] = {0, 1920, 1600, 1280, 960, 800, 640};   /* 0: automatic */
#endif
#if !SHELL_PORT
int front_host_screen_max_hz(void);
static BOOL screen_has_120hz(void) {
#if TARGET_OS_VISION
    return NO;
#else
    return front_host_screen_max_hz() >= 120;
#endif
}
static BOOL mfx_interp_supported(void) {
#if TARGET_OS_VISION
    return NO;
#else
    if (@available(iOS 26.0, *)) {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        return dev != nil
            && [MTLFXFrameInterpolatorDescriptor supportsDevice:dev]
            && [MTLFXFrameInterpolatorDescriptor supportsMetal4FX:dev];
    }
    return NO;
#endif
}
#endif
static const int HUD_MODES[] = {HUD_MODE_OFF, HUD_MODE_BARE, HUD_MODE_MINIMAL, HUD_MODE_ALL, HUD_MODE_FULL};
static NSString *hud_title(int mode) {
    switch (mode) {
    case HUD_MODE_OFF: return T(@"关", @"Off");
    case HUD_MODE_BARE: return T(@"极简 FPS", @"Bare FPS");
    case HUD_MODE_MINIMAL: return T(@"FPS 与游玩时间", @"FPS + playtime");
    case HUD_MODE_FULL: return T(@"FPS 和帧调试信息", @"FPS and frame debug info");
    default: return T(@"全部", @"All");
    }
}

/* The controller's focus moved to v: bring it into view inside the screen's scroll view (an iPhone in landscape shows
   a few rows only; after PR #2287). */
static void scroll_to(UIView *v) {
    UIView *s = v.superview;
    while (s && ![s isKindOfClass:UIScrollView.class]) s = s.superview;
    if (s) [(UIScrollView *)s scrollRectToVisible:[v convertRect:CGRectInset(v.bounds, 0, -24) toView:s] animated:YES];
}
static const unsigned SCENE_COUNT = sizeof SCENE_WIDTHS / sizeof *SCENE_WIDTHS;

@implementation TOTKAdvancedView {
    void (^_onBack)(void), (^_onStart)(void);
    pp_picture _pic;
    pp_metalfx _mfx;
    UILabel *_profileLabel;
    UISegmentedControl *_mode, *_fps, *_aspect;
#if !SHELL_PORT
    UISegmentedControl *_mfxInterp;
    UIButton *_manageUsers;
    NSArray<UIView *> *_baseControls;
#endif
#if defined(GAME_BOTW190) && !SHELL_PORT
    UISwitch *_cheatDurability, *_cheatInvincible, *_cheatStamina, *_cheatArrows;
    uint32_t _cheatMask;
    BOOL _cheatEnvOverride, _cheatEnvBad;
#endif
    UIView *_ramWarningBanner;
    UILabel *_ramWarningLabel;
    UIButton *_scene, *_metalfx, *_hud, *_play;
    UISwitch *_taa;
    NSMutableDictionary<NSValue *, UILabel *> *_effects;   // control -> the line under it
    NSArray<UIView *> *_controls;   // the controller's focus, top to bottom; Play last
    NSInteger _row;
    NSTimer *_poll;
    NSInteger _pollPauseCount;
    BOOL _held, _finished;
}

- (instancetype)initWithFrame:(CGRect)frame onBack:(void (^)(void))onBack onStart:(void (^)(void))onStart {
#if !SHELL_PORT
    return [self initWithFrame:frame onBack:onBack onStart:onStart onManageUsers:nil];
}

- (instancetype)initWithFrame:(CGRect)frame onBack:(void (^)(void))onBack onStart:(void (^)(void))onStart
                onManageUsers:(void (^)(void))onManageUsers {
#endif
    if (!(self = [super initWithFrame:frame])) return nil;
    _onBack = [onBack copy]; _onStart = [onStart copy];
#if !SHELL_PORT
    _onManageUsers = [onManageUsers copy];
#endif
    _pic = totk_current_picture(NULL, &_mfx);
    _held = YES;   // the press that opened this screen is still down: wait for every button to be let go first
    _effects = [NSMutableDictionary dictionary];
    self.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    self.backgroundColor = [UIColor colorWithRed:0.06 green:0.07 blue:0.10 alpha:1];

    UIButtonConfiguration *bc = [UIButtonConfiguration plainButtonConfiguration];
    bc.title = T(@"‹ 返回", @"‹ Back"); bc.baseForegroundColor = [UIColor colorWithRed:0.45 green:0.75 blue:1.0 alpha:1];
    __weak TOTKAdvancedView *me = self;   // the buttons' actions must not keep this view alive (after PR #2287)
    UIButton *back = [UIButton buttonWithConfiguration:bc primaryAction:[UIAction actionWithHandler:^(UIAction *a) { (void)a; [me back]; }]];
    UILabel *title = [UILabel new];
    title.text = T(@"进阶", @"Advanced"); title.font = [UIFont systemFontOfSize:22 weight:UIFontWeightBold]; title.textColor = UIColor.whiteColor;
    _profileLabel = [UILabel new];
    _profileLabel.font = [UIFont systemFontOfSize:14]; _profileLabel.textColor = [UIColor colorWithWhite:0.7 alpha:1];
    UIStackView *bar = [[UIStackView alloc] initWithArrangedSubviews:@[back, title, _profileLabel]];
    bar.distribution = UIStackViewDistributionEqualCentering; bar.alignment = UIStackViewAlignmentCenter;

#if defined(GAME_TOTK2) || defined(GAME_BOTW2)
    _mode = [self segments:@[T(@"掌机", @"Handheld"), T(@"底座", @"Docked")] action:@selector(modeChanged)];
#else
    _mode = [self segments:@[T(@"掌机 720p", @"Handheld 720p"), T(@"底座 1080p", @"Docked 1080p")] action:@selector(modeChanged)];
#endif
    _scene = [self menuButton];
    _metalfx = [self menuButton];
    _taa = [UISwitch new]; [_taa addTarget:self action:@selector(taaChanged) forControlEvents:UIControlEventValueChanged];
#if !defined(GAME_ACNH) && !SHELL_PORT
    _fps = [self segments:(screen_has_120hz() ? @[@"30", @"40", @"60", @"120"] : @[@"30 fps", @"60 fps"]) action:@selector(fpsChanged)];
#else
    _fps = [self segments:@[@"30 fps", @"60 fps"] action:@selector(fpsChanged)];
#endif
    NSMutableArray<UIView *> *rows = [NSMutableArray arrayWithObject:bar];
    NSMutableArray<UIView *> *controls = [NSMutableArray array];
    _ramWarningBanner = [self makeRamWarningBanner];
    [rows addObject:_ramWarningBanner];
    [self add:T(@"模式", @"Mode") control:_mode rows:rows controls:controls];
#if !SHELL_PORT   // a port draws its own scene and has no edge smoothing of ours (port_features.h)
#if defined(GAME_TOTK2) || defined(GAME_BOTW2)
    [self add:T(@"输出分辨率", @"Output resolution") control:_scene rows:rows controls:controls];
#else
    [self add:T(@"场景", @"Scene") control:_scene rows:rows controls:controls];
#endif
#endif
    [self add:@"MetalFX" control:_metalfx rows:rows controls:controls];
#if !SHELL_PORT
    [self add:T(@"边缘平滑", @"Edge smoothing") control:_taa rows:rows controls:controls];
#endif
#if SHELL_FPS_CHOICE   // Super Mario Odyssey runs at its own 60
    [self add:T(@"帧率", @"Frame rate") control:_fps rows:rows controls:controls];
#endif
#if !SHELL_PORT
    if (screen_has_120hz() && mfx_interp_supported()) {
        _mfxInterp = [self segments:@[T(@"关", @"Off"), @"40→80", @"60→120", T(@"不限", @"Max")] action:@selector(mfxInterpChanged)];
        [self add:T(@"MetalFX 补帧", @"MetalFX interp") control:_mfxInterp rows:rows controls:controls];
    }
#endif
#if !SHELL_PORT   // Zelda (TotK, BotW, NS2 Zelda) aspect toggle; ports have none (port_features.h)
    _aspect = [self segments:@[T(@"填满", @"Fill"), @"16:9"] action:@selector(aspectChanged)];
    [self add:T(@"画面比例", @"Aspect ratio") control:_aspect rows:rows controls:controls];
#endif

    /* The overlay (user 2026-11-20: "进阶 可以选 fps格式 比如 关闭"): the Mac panel's five choices, saved where the Settings
       pane keeps them (TOTK_HUD_MODE, which the app hands over at start; fps_overlay.c) and in force at once. */
    _hud = [self menuButton];
    [self add:T(@"性能信息", @"Overlay") control:_hud rows:rows controls:controls];
#if defined(GAME_BOTW190) && !SHELL_PORT
    _cheatDurability = [UISwitch new];
    _cheatInvincible = [UISwitch new];
    _cheatStamina    = [UISwitch new];
    _cheatArrows     = [UISwitch new];
    for (UISwitch *sw in @[_cheatDurability, _cheatInvincible, _cheatStamina, _cheatArrows])
        [sw addTarget:self action:@selector(cheatChanged) forControlEvents:UIControlEventValueChanged];
    const char *cheatEnv = getenv("TOTK_BOTW_CHEATS");
    NSString *cheatSaved = [NSUserDefaults.standardUserDefaults stringForKey:@"TOTK_BOTW_CHEATS"];
    _cheatMask = botw190_cheats_resolve(cheatEnv, cheatSaved.UTF8String, &_cheatEnvOverride, &_cheatEnvBad);
    [self add:T(@"装备不磨损", @"Equipment durability") control:_cheatDurability rows:rows controls:controls];
    [self add:T(@"无敌（含冰水）", @"Invincible incl. cold water") control:_cheatInvincible rows:rows controls:controls];
    [self add:T(@"无限精力", @"Infinite stamina") control:_cheatStamina rows:rows controls:controls];
    [self add:T(@"无限箭矢", @"Infinite arrows") control:_cheatArrows rows:rows controls:controls];
#endif
#if !SHELL_PORT
    UIButtonConfiguration *uc = [UIButtonConfiguration plainButtonConfiguration];
    uc.title = T(@"用户管理 ›", @"Manage Users ›");
    uc.baseForegroundColor = [UIColor colorWithRed:0.45 green:0.75 blue:1.0 alpha:1];
    _manageUsers = [UIButton buttonWithConfiguration:uc primaryAction:[UIAction actionWithHandler:^(UIAction *a) { (void)a; [me manageUsers]; }]];
    _manageUsers.accessibilityLabel = T(@"用户管理", @"Manage Users");
    _manageUsers.hidden = (_onManageUsers == nil);
    [rows addObject:_manageUsers];
#endif
    UIButtonConfiguration *pc = [UIButtonConfiguration filledButtonConfiguration];
    pc.title = T(@"开始游戏", @"Play"); pc.image = [UIImage systemImageNamed:@"play.fill"]; pc.imagePadding = 8;
    pc.baseBackgroundColor = [UIColor colorWithRed:0.10 green:0.63 blue:1.0 alpha:1]; pc.cornerStyle = UIButtonConfigurationCornerStyleCapsule;
    pc.contentInsets = NSDirectionalEdgeInsetsMake(14, 40, 14, 40);
    _play = [UIButton buttonWithConfiguration:pc primaryAction:[UIAction actionWithHandler:^(UIAction *a) { (void)a; [me play]; }]];
    [rows addObject:_play];
#if !SHELL_PORT
    _baseControls = [controls copy];
    [self rebuildControlsKeepingFocus:NO];
#else
    [controls addObject:_play];
    _controls = controls; _row = (NSInteger)controls.count - 1;
#endif

    UIStackView *stack = [[UIStackView alloc] initWithArrangedSubviews:rows];
    stack.axis = UILayoutConstraintAxisVertical; stack.alignment = UIStackViewAlignmentFill; stack.spacing = 14;
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    UIScrollView *scroll = [UIScrollView new];   // an iPhone in landscape has room for a few rows only
    scroll.translatesAutoresizingMaskIntoConstraints = NO; scroll.alwaysBounceVertical = YES;
    [scroll addSubview:stack]; [self addSubview:scroll];
    UILayoutGuide *safe = self.safeAreaLayoutGuide, *content = scroll.contentLayoutGuide;
    [NSLayoutConstraint activateConstraints:@[
        [scroll.topAnchor constraintEqualToAnchor:safe.topAnchor], [scroll.bottomAnchor constraintEqualToAnchor:safe.bottomAnchor],
        [scroll.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor], [scroll.trailingAnchor constraintEqualToAnchor:safe.trailingAnchor],
        [stack.topAnchor constraintEqualToAnchor:content.topAnchor constant:20], [stack.bottomAnchor constraintEqualToAnchor:content.bottomAnchor constant:-20],
        [stack.centerXAnchor constraintEqualToAnchor:scroll.centerXAnchor],
        [stack.widthAnchor constraintEqualToConstant:MIN(560, frame.size.width - 48)]]];
    [self show];
    [self focus];
    [self startPolling];
    return self;
}

- (void)dealloc { [_poll invalidate]; }

- (void)startPolling {
    if (_poll || _finished || _pollPauseCount > 0) return;
    __weak TOTKAdvancedView *weak = self;
    _poll = [NSTimer scheduledTimerWithTimeInterval:1.0 / 60 repeats:YES block:^(NSTimer *t) { (void)t; [weak pollController]; }];
}

- (void)pauseControllerPolling {
    _pollPauseCount++;
    [_poll invalidate]; _poll = nil;
}

- (void)resumeControllerPolling {
    if (_pollPauseCount > 0) _pollPauseCount--;
    if (_pollPauseCount == 0 && !_finished && !_poll) {
        _held = YES;
        [self startPolling];
    }
}

- (UISegmentedControl *)segments:(NSArray *)items action:(SEL)action {
    UISegmentedControl *s = [[UISegmentedControl alloc] initWithItems:items];
    s.overrideUserInterfaceStyle = UIUserInterfaceStyleDark;
    [s addTarget:self action:action forControlEvents:UIControlEventValueChanged];
    return s;
}
- (UIButton *)menuButton {
    UIButtonConfiguration *c = [UIButtonConfiguration grayButtonConfiguration];
    c.image = [UIImage systemImageNamed:@"chevron.up.chevron.down"]; c.imagePlacement = NSDirectionalRectEdgeTrailing; c.imagePadding = 6;
    UIButton *b = [UIButton buttonWithConfiguration:c primaryAction:nil];
    b.showsMenuAsPrimaryAction = YES; b.overrideUserInterfaceStyle = UIUserInterfaceStyleDark;
    return b;
}
- (UIView *)makeRamWarningBanner {
    UIView *box = [UIView new];
    box.backgroundColor = [UIColor colorWithRed:0.35 green:0.24 blue:0.06 alpha:0.45];
    box.layer.cornerRadius = 10;
    box.layer.borderWidth = 1;
    box.layer.borderColor = [UIColor colorWithRed:1.0 green:0.78 blue:0.35 alpha:0.45].CGColor;
    box.hidden = YES;
    _ramWarningLabel = [UILabel new];
    _ramWarningLabel.font = [UIFont systemFontOfSize:13 weight:UIFontWeightMedium];
    _ramWarningLabel.textColor = [UIColor colorWithRed:1.0 green:0.86 blue:0.52 alpha:1];
    _ramWarningLabel.numberOfLines = 0;
    _ramWarningLabel.translatesAutoresizingMaskIntoConstraints = NO;
    [box addSubview:_ramWarningLabel];
    [NSLayoutConstraint activateConstraints:@[
        [_ramWarningLabel.topAnchor constraintEqualToAnchor:box.topAnchor constant:8],
        [_ramWarningLabel.bottomAnchor constraintEqualToAnchor:box.bottomAnchor constant:-8],
        [_ramWarningLabel.leadingAnchor constraintEqualToAnchor:box.leadingAnchor constant:12],
        [_ramWarningLabel.trailingAnchor constraintEqualToAnchor:box.trailingAnchor constant:-12]]];
    return box;
}
- (void)updateRamWarning {
    pp_profile profile = PP_CUSTOM;
    totk_current_picture(&profile, NULL);
    NSString *warn = TOTKPreflightLowMemoryWarningForPicture(&_pic, profile, _mfx, PP_THIS_GAME);
    if (warn.length) _ramWarningLabel.text = warn;
    _ramWarningBanner.hidden = (warn.length == 0);
}
#if !SHELL_PORT
- (void)setOnManageUsers:(void (^)(void))onManageUsers {
    _onManageUsers = [onManageUsers copy];
    if (_manageUsers) {
        _manageUsers.hidden = (_onManageUsers == nil);
        [self rebuildControlsKeepingFocus:YES];
    }
}
- (void)rebuildControlsKeepingFocus:(BOOL)keepFocus {
    UIView *focused = (keepFocus && _row >= 0 && _row < (NSInteger)_controls.count) ? _controls[_row] : nil;
    NSMutableArray<UIView *> *list = [_baseControls mutableCopy];
    if (_manageUsers && _onManageUsers != nil) [list addObject:_manageUsers];
    if (_play) [list addObject:_play];
    _controls = list;
    NSUInteger idx = focused ? [_controls indexOfObjectIdenticalTo:focused] : NSNotFound;
    _row = idx != NSNotFound ? (NSInteger)idx : (NSInteger)_controls.count - 1;
    if (keepFocus) [self focus];
}
- (void)manageUsers {
    void (^cb)(void) = _onManageUsers;
    if (cb) cb();
}
#endif
/* A row: its label and control, then the line saying what the choice does. */
- (void)add:(NSString *)label control:(UIView *)control rows:(NSMutableArray *)rows controls:(NSMutableArray *)controls {
    UILabel *l = [UILabel new];
    l.text = label; l.font = [UIFont systemFontOfSize:17 weight:UIFontWeightMedium]; l.textColor = [UIColor colorWithWhite:0.9 alpha:1];
    UIStackView *row = [[UIStackView alloc] initWithArrangedSubviews:@[l, control]];
    row.distribution = UIStackViewDistributionEqualSpacing; row.alignment = UIStackViewAlignmentCenter;
    UILabel *effect = [UILabel new];
    effect.font = [UIFont systemFontOfSize:13]; effect.textColor = [UIColor colorWithWhite:0.6 alpha:1]; effect.numberOfLines = 0;
    _effects[[NSValue valueWithNonretainedObject:control]] = effect;
    control.accessibilityLabel = label;   // VoiceOver: the row's name on the control, its effect line as the hint (effect:)
    [rows addObjectsFromArray:@[row, effect]]; [controls addObject:control];
}
- (void)effect:(UIView *)control text:(NSString *)text { _effects[[NSValue valueWithNonretainedObject:control]].text = text; control.accessibilityHint = text; }

static NSString *scene_title(unsigned w) {
    return w ? [NSString stringWithFormat:@"%u×%u", w, w * 9 / 16] : T(@"自动", @"Automatic");
}
static NSString *metalfx_title(pp_metalfx m) {
#if SHELL_PORT
    if (m != PP_MFX_OFF) return T(@"到屏幕", @"To the screen");
#elif defined(GAME_TOTK2) || defined(GAME_BOTW2)
    return m == PP_MFX_OFF ? T(@"关", @"Off") : m == PP_MFX_SCREEN ? T(@"到屏幕", @"To the screen") : T(@"场景（NS2 无效）", @"Scene (unused on NS2)");
#endif
    return m == PP_MFX_OFF ? T(@"关", @"Off") : m == PP_MFX_SCENE ? T(@"场景", @"Scene") : T(@"场景＋屏幕", @"Scene + screen");
}

/* Every control and line from _pic / _mfx. */
- (void)show {
    pp_profile profile; totk_current_picture(&profile, NULL);
    NSString *names[] = {T(@"品质", @"Quality"), T(@"性能", @"Performance"), T(@"省电", @"Economy"), T(@"自定义", @"Custom")};
    _profileLabel.text = [NSString stringWithFormat:T(@"画面：%@", @"Profile: %@"), names[profile]];
    _mode.selectedSegmentIndex = _pic.mode == PP_DOCKED ? 1 : 0;
    if (_fps.numberOfSegments == 4)
        _fps.selectedSegmentIndex = _pic.fps == 30 ? 0 : _pic.fps == 40 ? 1 : _pic.fps == 120 ? 3 : 2;
    else
        _fps.selectedSegmentIndex = _pic.fps == 30 ? 0 : 1;
    _taa.on = _pic.taa != 0;
    _aspect.selectedSegmentIndex = _pic.aspect_169 ? 1 : 0;
    __weak TOTKAdvancedView *weak = self;
    NSMutableArray<UIAction *> *scenes = [NSMutableArray array];
    for (unsigned i = 0; i < SCENE_COUNT; i++) {
        unsigned w = SCENE_WIDTHS[i];
        UIAction *a = [UIAction actionWithTitle:scene_title(w) image:nil identifier:nil handler:^(UIAction *x) { (void)x; [weak setScene:w]; }];
        a.state = w == _pic.scene_w ? UIMenuElementStateOn : UIMenuElementStateOff;
        [scenes addObject:a];
    }
    _scene.menu = [UIMenu menuWithChildren:scenes];
    [self title:_scene text:scene_title(_pic.scene_w)];
    NSMutableArray<UIAction *> *mfx = [NSMutableArray array];
    for (int m = PP_MFX_OFF; m <= PP_MFX_SCREEN; m++) {
#if SHELL_PORT || defined(GAME_TOTK2) || defined(GAME_BOTW2)   // no smaller scene to upscale (port_features.h / NS2 renders directly at TOTK_OUTPUT_RES)
        if (m == PP_MFX_SCENE) continue;
#endif
        UIAction *a = [UIAction actionWithTitle:metalfx_title((pp_metalfx)m) image:nil identifier:nil handler:^(UIAction *x) { (void)x; [weak setMetalfx:(pp_metalfx)m]; }];
        a.state = m == (int)_mfx ? UIMenuElementStateOn : UIMenuElementStateOff;
        [mfx addObject:a];
    }
    _metalfx.menu = [UIMenu menuWithChildren:mfx];
    [self title:_metalfx text:metalfx_title(_mfx)];
    int hud = fps_overlay_hud_mode();
    NSMutableArray<UIAction *> *huds = [NSMutableArray array];
    for (size_t i = 0; i < sizeof HUD_MODES / sizeof *HUD_MODES; i++) {
        int m = HUD_MODES[i];
        UIAction *a = [UIAction actionWithTitle:hud_title(m) image:nil identifier:nil handler:^(UIAction *x) { (void)x; [weak setHud:m]; }];
        a.state = m == hud ? UIMenuElementStateOn : UIMenuElementStateOff;
        [huds addObject:a];
    }
    _hud.menu = [UIMenu menuWithChildren:huds];
    [self title:_hud text:hud_title(hud)];
    [self effect:_hud text:hud == HUD_MODE_OFF ? T(@"不显示帧数和其他信息。", @"No frame rate or other information on screen.")
                                               : T(@"画面角上的帧数与信息，和 Mac 的“性能信息”一样。", @"The frame rate and information in the picture's corners, as the Mac's Overlay row.")];

    unsigned w = pp_scene_effective(&_pic, PP_THIS_GAME), limit = pp_scene_limit(&_pic, PP_THIS_GAME);
    BOOL docked = _pic.mode == PP_DOCKED;
#if defined(GAME_TOTK2) || defined(GAME_BOTW2)
    [self effect:_mode text:docked
        ? T(@"游戏的底座设置，默认输出 1920×1080，最高支持 2560×1440 底座输出。", @"The game's docked settings, 1920×1080 output by default, up to 2560×1440 docked.")
        : T(@"掌机设置，默认输出 1280×720，最高支持 1920×1080。", @"Handheld settings, 1280×720 output by default, up to 1920×1080.")];
    [self effect:_scene text:_pic.scene_w > w
        ? [NSString stringWithFormat:T(@"掌机模式最高 %u×%u：输出分辨率用 %u×%u。", @"Handheld goes up to %u×%u: output runs at %u×%u."), limit, limit * 9 / 16, w, w * 9 / 16]
        : [NSString stringWithFormat:T(@"NS2 输出分辨率 %u×%u（底座最高 2560×1440）：越低越凉、越省电。", @"NS2 output resolution %u×%u (up to 2560×1440 docked): lower runs cooler and saves battery."), w, w * 9 / 16]];
#else
    [self effect:_mode text:docked
        ? T(@"游戏的底座设置，输出 1920×1080。", @"The game's docked settings, 1920×1080 output.")
        : T(@"掌机设置，输出 1280×720。", @"Handheld settings, 1280×720 output.")];
    [self effect:_scene text:_pic.scene_w > w
        ? [NSString stringWithFormat:T(@"掌机模式最高 %u×%u：场景用 %u×%u。", @"Handheld goes up to %u×%u: the scene runs at %u×%u."), limit, limit * 9 / 16, w, w * 9 / 16]
        : [NSString stringWithFormat:T(@"场景 %u×%u。只影响 3D 世界：越低越凉、越省电，画面也越软。", @"Scene %u×%u. The 3D world only: lower runs cooler and saves battery, with a softer picture."), w, w * 9 / 16]];
#endif
#if SHELL_PORT   // as their Macs' picture row: MetalFX enlarges the game's picture to the screen's own pixels
    NSString *mfxText = _mfx == PP_MFX_OFF ? T(@"系统直接拉伸到屏幕。", @"The system scales the picture to the screen.")
        : T(@"MetalFX 把游戏画面放大到屏幕的原生像素：更清晰，更耗 GPU。", @"MetalFX enlarges the game's picture to the screen's own pixels: sharper, heavier on the GPU.");
#elif defined(GAME_TOTK2) || defined(GAME_BOTW2)
    NSString *mfxText = _mfx == PP_MFX_OFF ? T(@"系统直接把输出分辨率拉伸到屏幕。", @"The system scales the output resolution to the screen.")
        : _mfx == PP_MFX_SCREEN ? T(@"MetalFX 把 NS2 输出画面放大到屏幕原生像素（底座最高支持 2560×1440 输出）：最清晰，更耗 GPU。", @"MetalFX enlarges the NS2 output picture to the screen's native pixels (up to 2560×1440 docked output): the sharpest, heavier on the GPU.")
        : T(@"NS2 直接以输出分辨率渲染，无场景阶段放大；请选择“到屏幕”以放大到屏幕原生像素。", @"NS2 renders directly at the output resolution with no scene upscale stage; choose To the screen to enlarge to the screen's native pixels.");
#else
    NSString *mfxText = _mfx == PP_MFX_OFF ? T(@"游戏自己的放大。", @"The game's own upscale.")
        : !pp_mfx_scene_acts(&_pic, PP_THIS_GAME) ? T(@"场景不比画布小：MetalFX 没有场景要放大。", @"The scene is not smaller than the canvas: MetalFX has no scene to upscale.")
        : T(@"MetalFX 把场景放大到画布：更清晰，几乎不耗性能。", @"MetalFX upscales the scene into the canvas: sharper, at almost no cost.");
    if (_mfx == PP_MFX_SCREEN) mfxText = [mfxText stringByAppendingString:
        T(@"再把画布放大到屏幕：最清晰，最耗 GPU。", @" It also enlarges the canvas to the screen: the sharpest, the heaviest on the GPU.")];
#endif
    [self effect:_metalfx text:[mfxText stringByAppendingString:T(@"（独立于画面设置）", @" (a setting of its own, kept by every profile)")]];
    [self effect:_taa text:T(@"MetalFX 时间抗锯齿：边缘更稳，可能有轻微拖影。场景越大越吃 GPU：960×540 约 1 ms，1600×900 约 11 ms（iPad A16）。", @"MetalFX temporal anti-aliasing: steadier edges, slight ghosting possible. Its GPU cost grows with the scene: about 1 ms at 960×540, about 11 ms at 1600×900 (iPad A16).")];
#ifdef GAME_ACNH   // its 60 is the 60 FPS mod's speed corrections, chosen before the game starts (loader.c maps that text)
    [self effect:_fps text:_pic.fps == 30 ? T(@"30 fps：游戏原本的帧率，更凉、更省电。", @"30 fps: the game's own rate, cooler and easier on the battery.")
                                          : T(@"60 fps：60 帧补丁（tmouh/acnh-60fps）的速度修正；更流畅，也更吃性能。",
                                              @"60 fps: the speed corrections of the 60 FPS mod (tmouh/acnh-60fps); smoother, and heavier.")];
#else
    [self effect:_fps text:_pic.fps == 30 ? T(@"30 fps：更凉、更省电。", @"30 fps: cooler, easier on the battery.")
                         : _pic.fps == 40 ? T(@"40 fps：ProMotion 120 Hz 每 3 拍 1 帧，流畅且比 60 fps 更凉。", @"40 fps: every 3rd ProMotion 120 Hz refresh, smoother than 30 and cooler than 60.")
                         : _pic.fps == 120 ? T(@"120 fps：不固定上限，最高到 ProMotion 120 Hz 刷新率。", @"120 fps: uncapped up to the 120 Hz ProMotion display rate.")
                         : _pic.present_60 ? T(@"60 fps：按屏幕 60 Hz 固定节奏（沿用以前的自定义设置；重新选一次帧率就改成不固定上限）。",
                                               @"60 fps, paced at the screen's 60 Hz (kept from the old custom settings; choosing the frame rate again makes it uncapped).")
                                          : T(@"60 fps：不固定上限，最高到屏幕的刷新率。", @"60 fps: no fixed cap, up to the screen's rate.")];
#endif
    if (_aspect) [self effect:_aspect text:_pic.aspect_169 ? T(@"16:9，上下或左右加黑边。", @"16:9 with bars.")
                                                           : T(@"填满屏幕，不拉伸：镜头按屏幕比例取景。", @"Fills the screen without stretching: the camera takes the screen's shape.")];
#if !SHELL_PORT
    if (_mfxInterp) {
        _mfxInterp.selectedSegmentIndex = _pic.mfx_interp == 40 ? 1 : _pic.mfx_interp == 60 ? 2 : _pic.mfx_interp == 120 ? 3 : 0;
        [self effect:_mfxInterp text:_pic.mfx_interp == 40
            ? T(@"40→80 fps：游戏渲染 40 fps，MetalFX 补帧至 80 fps（自动启用 120 Hz ProMotion）。",
                @"40→80 fps: renders at 40 fps, MetalFX interpolates to 80 fps (enables 120 Hz ProMotion).")
            : _pic.mfx_interp == 60
            ? T(@"60→120 fps：游戏渲染 60 fps，MetalFX 补帧至 120 fps（自动启用 120 Hz ProMotion）。",
                @"60→120 fps: renders at 60 fps, MetalFX interpolates to 120 fps (enables 120 Hz ProMotion).")
            : _pic.mfx_interp == 120
            ? T(@"不限补帧（interpmax）：每个真实帧后补一帧，最高至 120 Hz ProMotion 刷新率。",
                @"Max interpolation (interpmax): interpolates every real frame up to 120 Hz ProMotion.")
            : T(@"关闭 MetalFX 补帧。开启后自动启用 120 Hz ProMotion 显示链路。",
                @"MetalFX frame interpolation off. Enabling it automatically activates 120 Hz ProMotion.")];
    }
#endif
#if defined(GAME_BOTW190) && !SHELL_PORT
    _cheatDurability.on = (_cheatMask & BOTW190_IOS_CHEAT_DURABILITY) != 0;
    _cheatInvincible.on = (_cheatMask & BOTW190_IOS_CHEAT_INVINCIBLE) != 0;
    _cheatStamina.on    = (_cheatMask & BOTW190_IOS_CHEAT_STAMINA) != 0;
    _cheatArrows.on     = (_cheatMask & BOTW190_IOS_CHEAT_ARROWS) != 0;
    for (UISwitch *sw in @[_cheatDurability, _cheatInvincible, _cheatStamina, _cheatArrows])
        sw.enabled = !_cheatEnvOverride;
    NSString *cheatSuffix = !_cheatEnvOverride ? @""
        : _cheatEnvBad ? T(@"（启动环境变量 TOTK_BOTW_CHEATS 无效，已全部关闭）", @" (launch env TOTK_BOTW_CHEATS invalid; all off)")
        : T(@"（已被启动环境变量 TOTK_BOTW_CHEATS 覆盖）", @" (overridden by launch env TOTK_BOTW_CHEATS)");
    [self effect:_cheatDurability text:[T(@"武器、弓箭与盾牌不消耗耐久（BotW 1.9.0 内置，不改代码页）。",
                                          @"Weapons, bows, and shields never lose durability (BotW 1.9.0 built-in, RX-safe).")
                                        stringByAppendingString:cheatSuffix]];
    [self effect:_cheatInvincible text:[T(@"免受伤害与冰水掉血（BotW 1.9.0 内置，不改代码页）。",
                                          @"Prevents damage including cold water drain (BotW 1.9.0 built-in, RX-safe).")
                                        stringByAppendingString:cheatSuffix]];
    [self effect:_cheatStamina    text:[T(@"奔跑、攀爬与滑翔不消耗精力（BotW 1.9.0 内置，不改代码页）。",
                                          @"Running, climbing, and gliding do not drain stamina (BotW 1.9.0 built-in, RX-safe).")
                                        stringByAppendingString:cheatSuffix]];
    [self effect:_cheatArrows     text:[T(@"射箭时不消耗箭矢数量（BotW 1.9.0 内置，不改代码页）。",
                                          @"Shooting arrows does not consume arrow count (BotW 1.9.0 built-in, RX-safe).")
                                        stringByAppendingString:cheatSuffix]];
#endif
    [self updateRamWarning];
}
- (void)setHud:(int)mode {
    fps_overlay_set_hud_mode(mode);
    [NSUserDefaults.standardUserDefaults setObject:[NSString stringWithFormat:@"%d", mode] forKey:@"TOTK_HUD_MODE"];
    [self show];
}
- (void)title:(UIButton *)b text:(NSString *)text { UIButtonConfiguration *c = b.configuration; c.title = text; b.configuration = c; }

/* Any control but MetalFX: the combination becomes Custom. */
- (void)changed { totk_save_custom_picture(&_pic); [self show]; }
- (void)modeChanged { _pic.mode = _mode.selectedSegmentIndex == 1 ? PP_DOCKED : PP_HANDHELD; [self changed]; }
- (void)setScene:(unsigned)w { _pic.scene_w = w; [self changed]; }
- (void)taaChanged { _pic.taa = _taa.on; [self changed]; }
- (void)fpsChanged {
    if (_fps.numberOfSegments == 4) {
        static const int rates[] = {30, 40, 60, 120};
        NSInteger idx = _fps.selectedSegmentIndex;
        _pic.fps = (idx >= 0 && idx < 4) ? rates[idx] : 60;
    } else _pic.fps = _fps.selectedSegmentIndex == 0 ? 30 : 60;
    _pic.present_60 = 0; _pic.mfx_interp = 0; [self changed];
}
#if !SHELL_PORT
- (void)mfxInterpChanged {
    static const int modes[] = {0, 40, 60, 120};
    NSInteger idx = _mfxInterp.selectedSegmentIndex;
    _pic.mfx_interp = (idx >= 0 && idx < 4) ? modes[idx] : 0;
    [self changed];
}
#endif
- (void)aspectChanged { _pic.aspect_169 = _aspect.selectedSegmentIndex == 1; [self changed]; }
- (void)setMetalfx:(pp_metalfx)m {
    _mfx = m;
    totk_choose_metalfx(m);   // its own setting: the profile stays
    [self show];
}
#if defined(GAME_BOTW190) && !SHELL_PORT
- (void)cheatChanged {
    if (_cheatEnvOverride) { [self show]; return; }
    uint32_t mask = 0u;
    if (_cheatDurability.on) mask |= BOTW190_IOS_CHEAT_DURABILITY;
    if (_cheatInvincible.on) mask |= BOTW190_IOS_CHEAT_INVINCIBLE;
    if (_cheatStamina.on)    mask |= BOTW190_IOS_CHEAT_STAMINA;
    if (_cheatArrows.on)     mask |= BOTW190_IOS_CHEAT_ARROWS;
    _cheatMask = mask;
    [NSUserDefaults.standardUserDefaults setObject:botw190_cheats_format(mask) forKey:@"TOTK_BOTW_CHEATS"];
    [self show];
}
#endif

- (void)finish { _finished = YES; [_poll invalidate]; _poll = nil; }
- (void)back { [self finish]; void (^go)(void) = _onBack; _onBack = nil; if (go) go(); }
- (void)play { [self finish]; void (^go)(void) = _onStart; _onStart = nil; if (go) go(); }

- (void)focus {
    for (NSUInteger i = 0; i < _controls.count; i++) {
        _controls[i].layer.borderWidth = (NSInteger)i == _row ? 2 : 0;
        _controls[i].layer.borderColor = [UIColor colorWithRed:0.10 green:0.63 blue:1.0 alpha:1].CGColor;
        _controls[i].layer.cornerRadius = _controls[i] == _play ? 26 : 9;
    }
    if (_row >= 0 && _row < (NSInteger)_controls.count) scroll_to(_controls[_row]);
}

/* Left / right: a segmented control's neighbour, a menu's next value, a switch on or off. */
- (void)step:(UIView *)at by:(int)d {
    if (at == _scene) {
        unsigned i = 0; while (i < SCENE_COUNT && SCENE_WIDTHS[i] != _pic.scene_w) i++;
        int n = (int)(i % SCENE_COUNT) + d; n = n < 0 ? 0 : n >= (int)SCENE_COUNT ? (int)SCENE_COUNT - 1 : n;
        [self setScene:SCENE_WIDTHS[n]];
    } else if (at == _hud) {
        int cur = fps_overlay_hud_mode(), n = (int)(sizeof HUD_MODES / sizeof *HUD_MODES), i = 0;
        while (i < n && HUD_MODES[i] != cur) i++;
        i = (i % n) + d; i = i < 0 ? 0 : i >= n ? n - 1 : i;
        [self setHud:HUD_MODES[i]];
    } else if (at == _metalfx) {
        int n = (int)_mfx + d; n = n < PP_MFX_OFF ? PP_MFX_OFF : n > PP_MFX_SCREEN ? PP_MFX_SCREEN : n;
#if SHELL_PORT || defined(GAME_TOTK2) || defined(GAME_BOTW2)
        n = d > 0 ? PP_MFX_SCREEN : PP_MFX_OFF;
#endif
        [self setMetalfx:(pp_metalfx)n];
    } else if ([at isKindOfClass:UISwitch.class]) {
        UISwitch *s = (UISwitch *)at;
        if (!s.enabled) return;
        s.on = d > 0;
        if (s == _taa) [self taaChanged];
#if defined(GAME_BOTW190) && !SHELL_PORT
        else if (s == _cheatDurability || s == _cheatInvincible || s == _cheatStamina || s == _cheatArrows) [self cheatChanged];
#endif
    } else if ([at isKindOfClass:UISegmentedControl.class]) {
        UISegmentedControl *s = (UISegmentedControl *)at;
        s.selectedSegmentIndex = MAX(0, MIN((NSInteger)s.numberOfSegments - 1, s.selectedSegmentIndex + d));
        [s sendActionsForControlEvents:UIControlEventValueChanged];
    }
}

- (void)pollController {
    if (_finished || _pollPauseCount > 0 || self.window.rootViewController.presentedViewController != nil) {
        _held = YES;
        return;
    }
    GCExtendedGamepad *g = GCController.current.extendedGamepad ?: GCController.controllers.firstObject.extendedGamepad;
    if (!g) return;
    float x = g.leftThumbstick.xAxis.value, y = g.leftThumbstick.yAxis.value;
    BOOL up = g.dpad.up.isPressed || y > 0.5, down = g.dpad.down.isPressed || y < -0.5;
    BOOL left = g.dpad.left.isPressed || x < -0.5, right = g.dpad.right.isPressed || x > 0.5;
    BOOL confirm = g.buttonA.isPressed || g.buttonMenu.isPressed, cancel = g.buttonB.isPressed;
    if (!(up || down || left || right || confirm || cancel)) { _held = NO; return; }
    if (_held) return;
    _held = YES;
    NSInteger last = (NSInteger)_controls.count - 1;
    if (cancel) { [self back]; return; }
    if (up) _row = MAX(0, _row - 1);
    else if (down) _row = MIN(last, _row + 1);
    else if ((left || right) && _row < last) [self step:_controls[_row] by:right ? 1 : -1];
    else if (confirm && _row == last) { [self play]; return; }
#if !SHELL_PORT
    else if (confirm && _manageUsers && _controls[_row] == _manageUsers) { [self manageUsers]; return; }
#endif
    else if (confirm) _row = last;
    [self focus];
}
@end
