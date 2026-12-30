#import "user_profile_view.h"
#include "port_features.h"
#include "totk_ui_lang.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#if !SHELL_PORT
#include "users.h"
#endif

/* Weak fallbacks so SHELL_PORT targets and standalone Foundation probes link with zero undefined
   symbols while Zelda builds override strongly from runtime/fs_host.c and runtime/gamepad.m. */
int runtime_fs_save_busy(void);
__attribute__((weak)) int runtime_fs_save_busy(void) { return 0; }
int runtime_fs_save_dirty(void);
__attribute__((weak)) int runtime_fs_save_dirty(void) { return 0; }
uint64_t runtime_fs_save_generation(void);
__attribute__((weak)) uint64_t runtime_fs_save_generation(void) { return 0; }
#if TARGET_OS_IPHONE
void runtime_gamepad_text_capture(int on);
__attribute__((weak)) void runtime_gamepad_text_capture(int on) { (void)on; }
#endif

static NSString *U(NSString *zh, NSString *en) { return totk_ui_zh() ? zh : en; }

BOOL TOTKUserProfilesSupported(void) {
#if !SHELL_PORT
    return YES;
#else
    return NO;
#endif
}

BOOL TOTKUserProfileNameIsValid(NSString *name, NSString **errorMessage) {
    if (errorMessage) *errorMessage = nil;
    if (!name) {
        if (errorMessage) *errorMessage = U(@"用户名不能为空。", @"User name cannot be empty.");
        return NO;
    }
    NSString *trimmed = [name stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    if (!trimmed.length) {
        if (errorMessage) *errorMessage = U(@"用户名不能为空。", @"User name cannot be empty.");
        return NO;
    }
    const char *utf8 = trimmed.UTF8String;
    if (!utf8 || !*utf8) {
        if (errorMessage) *errorMessage = U(@"用户名不能为空。", @"User name cannot be empty.");
        return NO;
    }
    size_t len = strlen(utf8);
    for (size_t i = 0; i < len; i++) {
        unsigned char ch = (unsigned char)utf8[i];
        if (ch < 0x20 || ch == 0x7f) {
            if (errorMessage) *errorMessage = U(@"用户名不能包含控制字符。", @"User name cannot contain control characters.");
            return NO;
        }
    }
    if (len > TOTK_USER_NAME_MAX_UTF8_BYTES) {
        if (errorMessage) {
            *errorMessage = U(@"用户名不能超过 31 字节（UTF-8）。",
                              @"User name must be at most 31 UTF-8 bytes.");
        }
        return NO;
    }
    return YES;
}

NSString *TOTKUserProfileSanitizedName(NSString *name) {
    if (!TOTKUserProfileNameIsValid(name, NULL)) return nil;
    return [name stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
}

NSURL *TOTKSaveDirectoryURL(void) {
    const char *envDir = getenv("TOTK_PROFILE_DIR");
    if (envDir && *envDir) {
        return [NSURL fileURLWithPath:@(envDir) isDirectory:YES];
    }
    NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject;
    if (!docs.length) docs = NSTemporaryDirectory();
    return [NSURL fileURLWithPath:[docs stringByAppendingPathComponent:@"save"] isDirectory:YES];
}

NSString *TOTKSaveExportZipFilename(NSDate *date) {
    NSDate *when = date ?: NSDate.date;
    NSDateFormatter *fmt = [NSDateFormatter new];
    fmt.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
    fmt.calendar = [NSCalendar calendarWithIdentifier:NSCalendarIdentifierGregorian];
    fmt.dateFormat = @"yyyyMMdd-HHmmss";
    return [NSString stringWithFormat:@"totk-save-%@.zip", [fmt stringFromDate:when]];
}

static NSError *save_export_error(NSInteger code, NSString *zh, NSString *en) {
    return [NSError errorWithDomain:@"org.macnativegames.save_export"
                               code:code
                           userInfo:@{NSLocalizedDescriptionKey: U(zh, en)}];
}

static const uint32_t kSaveExportDefaultWaitMs = 2500u;
static const int kSaveExportMaxSnapshotAttempts = 3;

static BOOL save_export_fs_quiescent(void) {
    return !runtime_fs_save_busy() && !runtime_fs_save_dirty();
}

static BOOL save_export_wait_quiescent(uint32_t maxWaitMs, uint32_t *waitedMsOut) {
    uint32_t waited = 0;
    if (save_export_fs_quiescent()) {
        if (waitedMsOut) *waitedMsOut = 0;
        return YES;
    }
    const uint32_t stepMs = 25u;
    while (waited < maxWaitMs) {
        uint32_t remain = maxWaitMs - waited;
        uint32_t chunk = remain < stepMs ? remain : stepMs;
        usleep((useconds_t)chunk * 1000u);
        waited += chunk;
        if (save_export_fs_quiescent()) {
            if (waitedMsOut) *waitedMsOut = waited;
            return YES;
        }
    }
    if (waitedMsOut) *waitedMsOut = waited;
    return save_export_fs_quiescent();
}

/* Lightweight stat manifest of regular save files (excluding volatile temp/cache subtrees) so concurrent
   in-place writes are detected even on targets without runtime_fs_save_generation(). */
static NSDictionary<NSString *, NSString *> *save_export_tree_manifest(NSURL *rootURL) {
    NSMutableDictionary<NSString *, NSString *> *manifest = [NSMutableDictionary dictionary];
    NSFileManager *fm = NSFileManager.defaultManager;
    NSString *rootPath = rootURL.path;
    NSDirectoryEnumerator<NSString *> *en = [fm enumeratorAtPath:rootPath];
    for (NSString *rel in en) {
        if ([rel isEqualToString:@"temp"] || [rel isEqualToString:@"cache"]) {
            [en skipDescendants];
            continue;
        }
        NSString *full = [rootPath stringByAppendingPathComponent:rel];
        struct stat st;
        if (lstat(full.fileSystemRepresentation, &st) != 0) continue;
        if (!S_ISREG(st.st_mode)) continue;
        manifest[rel] = [NSString stringWithFormat:@"%llu:%lld:%ld:%ld",
                         (unsigned long long)st.st_ino,
                         (long long)st.st_size,
                         (long)st.st_mtimespec.tv_sec,
                         (long)st.st_mtimespec.tv_nsec];
    }
    return manifest;
}

/* Copies committed save contents from `saveDirURL` into `stagedSaveDir`, skipping volatile `temp` and `cache`
   top-level directories that fs_host.c does not treat as save data. */
static BOOL save_export_stage_directory(NSFileManager *fm, NSURL *saveDirURL, NSURL *stagedSaveDir, NSError **errorOut) {
    if (![fm createDirectoryAtURL:stagedSaveDir withIntermediateDirectories:YES attributes:nil error:errorOut]) {
        return NO;
    }
    NSArray<NSURL *> *entries = [fm contentsOfDirectoryAtURL:saveDirURL
                                  includingPropertiesForKeys:@[NSURLIsDirectoryKey]
                                                     options:0
                                                       error:errorOut];
    if (!entries) return NO;
    for (NSURL *item in entries) {
        NSString *name = item.lastPathComponent;
        NSNumber *isDir = nil;
        [item getResourceValue:&isDir forKey:NSURLIsDirectoryKey error:nil];
        if (isDir.boolValue && ([name isEqualToString:@"temp"] || [name isEqualToString:@"cache"])) {
            continue;
        }
        NSURL *dst = [stagedSaveDir URLByAppendingPathComponent:name];
        if (![fm copyItemAtURL:item toURL:dst error:errorOut]) {
            return NO;
        }
    }
    return YES;
}

NSURL *TOTKSaveExportCreateZip(NSURL *saveDirURL, NSURL *destinationDirURL, NSDate *timestamp, NSError **errorOut) {
    return TOTKSaveExportCreateZipWithTimeout(saveDirURL, destinationDirURL, timestamp, kSaveExportDefaultWaitMs, errorOut);
}

NSURL *TOTKSaveExportCreateZipWithTimeout(NSURL *saveDirURL,
                                          NSURL *destinationDirURL,
                                          NSDate *timestamp,
                                          uint32_t maxWaitMs,
                                          NSError **errorOut) {
    if (errorOut) *errorOut = nil;
    if (!saveDirURL || !saveDirURL.isFileURL) {
        if (errorOut) *errorOut = save_export_error(1, @"存档目录路径无效。", @"Invalid save directory path.");
        return nil;
    }
    NSFileManager *fm = NSFileManager.defaultManager;
    BOOL isDir = NO;
    if (![fm fileExistsAtPath:saveDirURL.path isDirectory:&isDir] || !isDir) {
        if (errorOut) *errorOut = save_export_error(2, @"未找到存档目录。", @"Save directory was not found.");
        return nil;
    }
    NSURL *destDir = destinationDirURL ?: fm.temporaryDirectory;
    NSError *dirErr = nil;
    if (![fm createDirectoryAtURL:destDir withIntermediateDirectories:YES attributes:nil error:&dirErr]) {
        if (errorOut) *errorOut = dirErr ?: save_export_error(3, @"无法创建临时导出目录。", @"Could not create temporary export folder.");
        return nil;
    }

    /* Take a consistent committed-save snapshot in a private staging folder before zipping so concurrent
       game pwrite() calls to Documents/save can never produce a torn or half-written ZIP archive. */
    NSURL *stageRoot = [fm.temporaryDirectory URLByAppendingPathComponent:
                        [NSString stringWithFormat:@"totk-save-stage-%@", NSUUID.UUID.UUIDString]
                                                              isDirectory:YES];
    NSString *folderName = saveDirURL.lastPathComponent.length ? saveDirURL.lastPathComponent : @"save";
    NSURL *stagedSaveDir = [stageRoot URLByAppendingPathComponent:folderName isDirectory:YES];

    BOOL snapshotReady = NO;
    BOOL sawBusyOrRace = NO;
    NSError *stageErr = nil;
    uint32_t remainingWaitMs = maxWaitMs;

    for (int attempt = 0; attempt < kSaveExportMaxSnapshotAttempts; attempt++) {
        uint32_t waited = 0;
        if (!save_export_wait_quiescent(remainingWaitMs, &waited)) {
            sawBusyOrRace = YES;
            break;
        }
        remainingWaitMs = waited >= remainingWaitMs ? 0u : (remainingWaitMs - waited);

        uint64_t genBefore = runtime_fs_save_generation();
        if (!save_export_fs_quiescent()) {
            sawBusyOrRace = YES;
            continue;
        }
        NSDictionary<NSString *, NSString *> *manifestBefore = save_export_tree_manifest(saveDirURL);
        if (!save_export_fs_quiescent() || runtime_fs_save_generation() != genBefore) {
            sawBusyOrRace = YES;
            continue;
        }

        [fm removeItemAtURL:stageRoot error:nil];
        NSError *copyStageErr = nil;
        BOOL staged = save_export_stage_directory(fm, saveDirURL, stagedSaveDir, &copyStageErr);
        BOOL busyOrDirtyAfter = !save_export_fs_quiescent();
        uint64_t genAfter = runtime_fs_save_generation();
        NSDictionary<NSString *, NSString *> *manifestAfter = staged ? save_export_tree_manifest(saveDirURL) : nil;
        BOOL busyOrDirtyFinal = !save_export_fs_quiescent();
        uint64_t genFinal = runtime_fs_save_generation();

        if (staged && !busyOrDirtyAfter && !busyOrDirtyFinal &&
            genAfter == genBefore && genFinal == genBefore &&
            [manifestBefore isEqualToDictionary:manifestAfter]) {
            snapshotReady = YES;
            break;
        }
        [fm removeItemAtURL:stageRoot error:nil];
        if (busyOrDirtyAfter || busyOrDirtyFinal || genAfter != genBefore || genFinal != genBefore ||
            (staged && ![manifestBefore isEqualToDictionary:manifestAfter])) {
            sawBusyOrRace = YES;
            continue;
        }
        stageErr = copyStageErr;
        break;
    }

    if (!snapshotReady) {
        [fm removeItemAtURL:stageRoot error:nil];
        if (errorOut) {
            if (sawBusyOrRace) {
                *errorOut = save_export_error(5,
                                              @"游戏正在写入存档，请稍后再试导出。",
                                              @"The game is currently saving. Please wait a moment and try exporting again.");
            } else {
                *errorOut = stageErr ?: save_export_error(4, @"打包存档 ZIP 失败。", @"Failed to package save ZIP.");
            }
        }
        return nil;
    }

    NSURL *destURL = [destDir URLByAppendingPathComponent:TOTKSaveExportZipFilename(timestamp)];
    NSFileCoordinator *coordinator = [[NSFileCoordinator alloc] initWithFilePresenter:nil];
    NSError *coordErr = nil;
    __block NSURL *stagedURL = nil;
    __block NSError *copyErr = nil;
    [coordinator coordinateReadingItemAtURL:stagedSaveDir
                                    options:NSFileCoordinatorReadingForUploading
                                      error:&coordErr
                                 byAccessor:^(NSURL *newURL) {
        [fm removeItemAtURL:destURL error:nil];
        if ([fm copyItemAtURL:newURL toURL:destURL error:&copyErr]) {
            stagedURL = destURL;
        }
    }];
    [fm removeItemAtURL:stageRoot error:nil];
    if (!stagedURL) {
        if (errorOut) {
            *errorOut = copyErr ?: coordErr ?: save_export_error(4, @"打包存档 ZIP 失败。", @"Failed to package save ZIP.");
        }
        return nil;
    }
    return stagedURL;
}

#if TARGET_OS_IPHONE

@implementation TOTKUserProfileView {
    void (^_onBack)(void);
    UILabel *_countLabel;
    UILabel *_activeLabel;
    UIStackView *_listStack;
    UIButton *_addButton;
    UIButton *_exportButton;
    UILabel *_statusLabel;
    BOOL _exporting;
    BOOL _gamepadCaptureHeld;
}

- (instancetype)initWithFrame:(CGRect)frame onBack:(void (^)(void))onBack {
    if (!(self = [super initWithFrame:frame])) return nil;
    _onBack = [onBack copy];
    self.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    self.backgroundColor = [UIColor colorWithRed:0.06 green:0.07 blue:0.10 alpha:1];
    self.overrideUserInterfaceStyle = UIUserInterfaceStyleDark;

    __weak TOTKUserProfileView *weakSelf = self;
    UIButtonConfiguration *backCfg = [UIButtonConfiguration plainButtonConfiguration];
    backCfg.title = U(@"‹ 返回", @"‹ Back");
    backCfg.baseForegroundColor = [UIColor colorWithRed:0.45 green:0.75 blue:1.0 alpha:1];
    UIButton *backBtn = [UIButton buttonWithConfiguration:backCfg
                                            primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
        (void)a;
        [weakSelf handleBack];
    }]];

    UILabel *title = [UILabel new];
    title.text = U(@"本地用户与存档", @"Local Users & Saves");
    title.font = [UIFont systemFontOfSize:22 weight:UIFontWeightBold];
    title.textColor = UIColor.whiteColor;

    _countLabel = [UILabel new];
    _countLabel.font = [UIFont systemFontOfSize:14];
    _countLabel.textColor = [UIColor colorWithWhite:0.7 alpha:1];

    UIStackView *bar = [[UIStackView alloc] initWithArrangedSubviews:@[backBtn, title, _countLabel]];
    bar.distribution = UIStackViewDistributionEqualCentering;
    bar.alignment = UIStackViewAlignmentCenter;

    _activeLabel = [UILabel new];
    _activeLabel.font = [UIFont systemFontOfSize:14];
    _activeLabel.textColor = [UIColor colorWithWhite:0.72 alpha:1];
    _activeLabel.numberOfLines = 0;

    _listStack = [UIStackView new];
    _listStack.axis = UILayoutConstraintAxisVertical;
    _listStack.alignment = UIStackViewAlignmentFill;
    _listStack.spacing = 10;

    UIButtonConfiguration *addCfg = [UIButtonConfiguration grayButtonConfiguration];
    addCfg.title = U(@"添加本地用户…", @"Add Local User…");
    addCfg.image = [UIImage systemImageNamed:@"person.badge.plus"];
    addCfg.imagePadding = 8;
    addCfg.cornerStyle = UIButtonConfigurationCornerStyleMedium;
    _addButton = [UIButton buttonWithConfiguration:addCfg
                                     primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
        (void)a;
        [weakSelf promptAddUser];
    }]];

    UIButtonConfiguration *expCfg = [UIButtonConfiguration filledButtonConfiguration];
    expCfg.title = U(@"导出存档备份（ZIP）", @"Export Saves (ZIP)");
    expCfg.image = [UIImage systemImageNamed:@"square.and.arrow.up"];
    expCfg.imagePadding = 8;
    expCfg.baseBackgroundColor = [UIColor colorWithRed:0.10 green:0.63 blue:1.0 alpha:1];
    expCfg.cornerStyle = UIButtonConfigurationCornerStyleCapsule;
    expCfg.contentInsets = NSDirectionalEdgeInsetsMake(12, 24, 12, 24);
    _exportButton = [UIButton buttonWithConfiguration:expCfg
                                        primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
        (void)a;
        TOTKUserProfileView *strongSelf = weakSelf;
        if (strongSelf) [strongSelf exportSavesFromSourceView:strongSelf->_exportButton];
    }]];

    _statusLabel = [UILabel new];
    _statusLabel.font = [UIFont systemFontOfSize:13];
    _statusLabel.textColor = [UIColor colorWithWhite:0.62 alpha:1];
    _statusLabel.numberOfLines = 0;

    NSMutableArray<UIView *> *rows = [NSMutableArray arrayWithObjects:bar, _activeLabel, _listStack, nil];
    if (TOTKUserProfilesSupported()) {
        [rows addObject:_addButton];
    }
    [rows addObjectsFromArray:@[_exportButton, _statusLabel]];

    UIStackView *stack = [[UIStackView alloc] initWithArrangedSubviews:rows];
    stack.axis = UILayoutConstraintAxisVertical;
    stack.alignment = UIStackViewAlignmentFill;
    stack.spacing = 14;
    stack.translatesAutoresizingMaskIntoConstraints = NO;

    UIScrollView *scroll = [UIScrollView new];
    scroll.translatesAutoresizingMaskIntoConstraints = NO;
    scroll.alwaysBounceVertical = YES;
    [scroll addSubview:stack];
    [self addSubview:scroll];

    UILayoutGuide *safe = self.safeAreaLayoutGuide;
    UILayoutGuide *content = scroll.contentLayoutGuide;
    NSLayoutConstraint *maxW = [stack.widthAnchor constraintLessThanOrEqualToConstant:560];
    NSLayoutConstraint *prefW = [stack.widthAnchor constraintEqualToAnchor:safe.widthAnchor constant:-48];
    prefW.priority = UILayoutPriorityDefaultHigh;
    [NSLayoutConstraint activateConstraints:@[
        [scroll.topAnchor constraintEqualToAnchor:safe.topAnchor],
        [scroll.bottomAnchor constraintEqualToAnchor:safe.bottomAnchor],
        [scroll.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor],
        [scroll.trailingAnchor constraintEqualToAnchor:safe.trailingAnchor],
        [stack.topAnchor constraintEqualToAnchor:content.topAnchor constant:20],
        [stack.bottomAnchor constraintEqualToAnchor:content.bottomAnchor constant:-20],
        [stack.centerXAnchor constraintEqualToAnchor:scroll.centerXAnchor],
        maxW,
        prefW,
    ]];

    [self reloadUsers];
    return self;
}

- (UIViewController *)presentingController {
    UIViewController *vc = self.window.rootViewController;
    while (vc.presentedViewController) vc = vc.presentedViewController;
    return vc;
}

- (void)showAlertTitle:(NSString *)title message:(NSString *)message {
    UIViewController *vc = [self presentingController];
    if (!vc) return;
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:title
                                                                   message:message
                                                            preferredStyle:UIAlertControllerStyleAlert];
    [alert addAction:[UIAlertAction actionWithTitle:U(@"好", @"OK") style:UIAlertActionStyleDefault handler:nil]];
    [vc presentViewController:alert animated:YES completion:nil];
}

- (BOOL)isCapturingGamepadInput {
    return _gamepadCaptureHeld;
}

- (void)beginGamepadInputCapture {
    if (!_gamepadCaptureHeld) {
        _gamepadCaptureHeld = YES;
        runtime_gamepad_text_capture(1);
    }
}

- (void)endGamepadInputCapture {
    if (_gamepadCaptureHeld) {
        _gamepadCaptureHeld = NO;
        runtime_gamepad_text_capture(0);
    }
}

- (void)didMoveToWindow {
    [super didMoveToWindow];
    if (!self.window && !self.superview) {
        [self endGamepadInputCapture];
    }
}

- (void)dealloc {
    if (_gamepadCaptureHeld) {
        _gamepadCaptureHeld = NO;
        runtime_gamepad_text_capture(0);
    }
}

- (void)handleBack {
    void (^go)(void) = _onBack;
    _onBack = nil;
    if (go) go();
    if (!self.window) {
        [self endGamepadInputCapture];
    }
}

- (void)reloadUsers {
    for (UIView *sub in [_listStack.arrangedSubviews copy]) {
        [_listStack removeArrangedSubview:sub];
        [sub removeFromSuperview];
    }
#if !SHELL_PORT
    RuntimeUser users[RUNTIME_USERS_MAX];
    int count = runtime_users_get(users, RUNTIME_USERS_MAX);
    RuntimeUser active = {0, 0, ""};
    RuntimeUser next = {0, 0, ""};
    BOOL hasActive = runtime_users_active(&active) == 0;
    BOOL hasNext = runtime_users_next(&next) == 0;

    _countLabel.text = [NSString stringWithFormat:@"%d / %d", count, RUNTIME_USERS_MAX];
    NSString *activeName = hasActive && active.name[0] ? @(active.name) : U(@"本地用户", @"Local");
    _activeLabel.text = [NSString stringWithFormat:
        U(@"本次运行用户：%@（切换用户将在下次启动游戏后生效）",
          @"Active this run: %@ (switching user takes effect on next launch)"),
        activeName];

    __weak TOTKUserProfileView *weakSelf = self;
    for (int i = 0; i < count; i++) {
        BOOL isActive = hasActive && users[i].lo == active.lo && users[i].hi == active.hi;
        BOOL isNext = hasNext && users[i].lo == next.lo && users[i].hi == next.hi;
        NSString *name = users[i].name[0] ? @(users[i].name) : [NSString stringWithFormat:@"User %d", i + 1];
        NSMutableArray<NSString *> *tags = [NSMutableArray array];
        if (isActive) [tags addObject:U(@"当前运行", @"active")];
        if (isNext) [tags addObject:U(@"下次启动", @"next launch")];

        UIButtonConfiguration *cfg = isNext ? [UIButtonConfiguration tintedButtonConfiguration]
                                            : [UIButtonConfiguration grayButtonConfiguration];
        cfg.title = name;
        if (tags.count) cfg.subtitle = [tags componentsJoinedByString:@" · "];
        cfg.image = [UIImage systemImageNamed:(isNext ? @"checkmark.circle.fill" : @"person.circle")];
        cfg.imagePadding = 10;
        cfg.contentInsets = NSDirectionalEdgeInsetsMake(10, 14, 10, 14);
        cfg.cornerStyle = UIButtonConfigurationCornerStyleMedium;
        int chosenIndex = i;
        UIButton *rowBtn = [UIButton buttonWithConfiguration:cfg
                                               primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
            (void)a;
            [weakSelf selectUserAtIndex:chosenIndex];
        }]];
        rowBtn.contentHorizontalAlignment = UIControlContentHorizontalAlignmentLeading;
        [_listStack addArrangedSubview:rowBtn];
    }

    _addButton.enabled = count < RUNTIME_USERS_MAX;
    _statusLabel.text = count >= RUNTIME_USERS_MAX
        ? U(@"已达到 8 个本地用户上限。可通过上方按钮导出存档 ZIP 备份。",
            @"Maximum of 8 local users reached. Use Export Saves (ZIP) above to back up saves.")
        : U(@"每个本地用户拥有独立存档目录，可通过上方按钮将 Documents/save 导出为带时间戳的 ZIP。",
            @"Each local user has its own save folder. Export packages Documents/save as a timestamped ZIP.");
#else
    _countLabel.text = U(@"单用户", @"Single user");
    _activeLabel.text = U(@"当前移植版本使用单用户存档，但支持导出存档备份（ZIP）。",
                          @"This port build uses a single local save profile and supports ZIP save backup.");
    _addButton.enabled = NO;
    _statusLabel.text = U(@"点击上方按钮可将存档目录导出为带时间戳的 ZIP 备份。",
                          @"Use Export Saves (ZIP) above to share a timestamped ZIP archive of your saves.");
#endif
}

#if !SHELL_PORT
- (void)selectUserAtIndex:(int)index {
    if (runtime_users_choose(index) != 0) {
        [self showAlertTitle:U(@"无法切换用户", @"Could Not Switch User")
                     message:U(@"选中的用户槽位无效。", @"The selected user slot is not valid.")];
        return;
    }
    [self reloadUsers];
}
#endif

- (void)promptAddUser {
#if !SHELL_PORT
    RuntimeUser existing[RUNTIME_USERS_MAX];
    if (runtime_users_get(existing, RUNTIME_USERS_MAX) >= RUNTIME_USERS_MAX) {
        [self showAlertTitle:U(@"用户数已满", @"User Limit Reached")
                     message:U(@"最多支持 8 个本地用户。", @"At most 8 local users are supported.")];
        return;
    }
    UIViewController *vc = [self presentingController];
    if (!vc) return;
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:U(@"添加本地用户", @"Add Local User")
                                                                   message:U(@"请输入新用户名（非空，最多 31 字节 UTF-8）。",
                                                                             @"Enter a new user name (non-empty, at most 31 UTF-8 bytes).")
                                                            preferredStyle:UIAlertControllerStyleAlert];
    [alert addTextFieldWithConfigurationHandler:^(UITextField *tf) {
        tf.placeholder = U(@"用户名", @"User name");
        tf.autocorrectionType = UITextAutocorrectionTypeNo;
        tf.clearButtonMode = UITextFieldViewModeWhileEditing;
    }];
    __weak TOTKUserProfileView *weakSelf = self;
    [alert addAction:[UIAlertAction actionWithTitle:U(@"取消", @"Cancel") style:UIAlertActionStyleCancel handler:nil]];
    [alert addAction:[UIAlertAction actionWithTitle:U(@"添加", @"Add") style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) {
        (void)a;
        TOTKUserProfileView *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *raw = alert.textFields.firstObject.text ?: @"";
        NSString *errMsg = nil;
        if (!TOTKUserProfileNameIsValid(raw, &errMsg)) {
            [strongSelf showAlertTitle:U(@"用户名无效", @"Invalid User Name") message:errMsg];
            return;
        }
        NSString *clean = TOTKUserProfileSanitizedName(raw);
        if (!clean || runtime_users_add(clean.UTF8String) < 0) {
            [strongSelf showAlertTitle:U(@"添加失败", @"Could Not Add User")
                               message:U(@"无法保存新用户，请确认未达到 8 个用户上限。",
                                         @"Could not save the new user. Ensure the 8-user limit has not been reached.")];
            return;
        }
        [strongSelf reloadUsers];
    }]];
    [vc presentViewController:alert animated:YES completion:nil];
#else
    [self showAlertTitle:U(@"不支持多用户", @"Multi-User Unavailable")
                 message:U(@"当前移植版本仅使用单一本地用户。", @"This port build uses a single local user.")];
#endif
}

- (void)exportSavesFromSourceView:(UIView *)sourceView {
    if (_exporting) return;
    _exporting = YES;
    _exportButton.enabled = NO;
    NSURL *saveDir = TOTKSaveDirectoryURL();
    UIView *anchorView = sourceView ?: _exportButton ?: self;
    __weak TOTKUserProfileView *weakSelf = self;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSError *err = nil;
        NSURL *zipURL = TOTKSaveExportCreateZip(saveDir, nil, NSDate.date, &err);
        dispatch_async(dispatch_get_main_queue(), ^{
            TOTKUserProfileView *strongSelf = weakSelf;
            if (!strongSelf) {
                if (zipURL) [NSFileManager.defaultManager removeItemAtURL:zipURL error:nil];
                return;
            }
            strongSelf->_exporting = NO;
            strongSelf->_exportButton.enabled = YES;
            if (!zipURL) {
                [strongSelf showAlertTitle:U(@"导出存档失败", @"Save Export Failed")
                                   message:err.localizedDescription ?: U(@"无法创建存档 ZIP。", @"Could not create save ZIP.")];
                return;
            }
            UIViewController *vc = [strongSelf presentingController];
            if (!vc) {
                [NSFileManager.defaultManager removeItemAtURL:zipURL error:nil];
                return;
            }
            UIActivityViewController *activity = [[UIActivityViewController alloc] initWithActivityItems:@[zipURL]
                                                                                   applicationActivities:nil];
            UIPopoverPresentationController *popover = activity.popoverPresentationController;
            if (popover) {
                UIView *target = anchorView.window ? anchorView : strongSelf;
                popover.sourceView = target;
                popover.sourceRect = target.bounds;
                popover.permittedArrowDirections = UIPopoverArrowDirectionAny;
            }
            NSURL *zipToClean = zipURL;
            activity.completionWithItemsHandler = ^(UIActivityType activityType,
                                                    BOOL completed,
                                                    NSArray *returnedItems,
                                                    NSError *activityError) {
                (void)activityType;
                (void)completed;
                (void)returnedItems;
                (void)activityError;
                [NSFileManager.defaultManager removeItemAtURL:zipToClean error:nil];
            };
            [vc presentViewController:activity animated:YES completion:nil];
        });
    });
}

@end
#endif
