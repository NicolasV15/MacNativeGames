#pragma once
#include <TargetConditionals.h>
#import <Foundation/Foundation.h>
#if TARGET_OS_IPHONE
#import <UIKit/UIKit.h>
#endif

/* Local user profile switcher and Documents/save ZIP exporter for iOS / iPadOS.
   - Zelda builds (!SHELL_PORT) talk to runtime/users.h (up to 8 local users; switching takes effect on next launch).
   - SHELL_PORT builds compile and link without referencing runtime_users_* symbols while keeping save ZIP export.
   - Pure Foundation helpers below are also available on macOS so unit tests can exercise validation and ZIP export. */

#define TOTK_USER_NAME_MAX_UTF8_BYTES 31

/* YES when this build supports multi-user switching via runtime/users.h (!SHELL_PORT). */
BOOL TOTKUserProfilesSupported(void);

/* Validates a new local user name: trimmed non-empty, no control characters, and <= 31 UTF-8 bytes.
   On failure returns NO and optionally writes a localized bilingual error message. */
BOOL TOTKUserProfileNameIsValid(NSString *name, NSString **errorMessage);

/* Returns the trimmed user name if valid, or nil if invalid. */
NSString *TOTKUserProfileSanitizedName(NSString *name);

/* Resolves the save directory to export (TOTK_PROFILE_DIR when set, otherwise Documents/save). */
NSURL *TOTKSaveDirectoryURL(void);

/* Formats a deterministic timestamped backup ZIP filename (e.g. "totk-save-20261230-143746.zip"). */
NSString *TOTKSaveExportZipFilename(NSDate *date);

/* Creates a consistent committed-save snapshot in a temporary staging directory (waiting briefly across
   active save writes via runtime_fs_save_busy() / runtime_fs_save_generation() and retrying if a save write
   occurs mid-copy; refusing cleanly rather than zipping a half-written save), packages the snapshot using
   NSFileCoordinatorReadingForUploading, and copies it into `destinationDirURL` (defaulting to the temporary
   directory). The caller owns the returned temporary ZIP URL and should delete it once sharing completes. */
NSURL *TOTKSaveExportCreateZip(NSURL *saveDirURL, NSURL *destinationDirURL, NSDate *timestamp, NSError **errorOut);

/* Variant with an explicit wait budget in milliseconds when a save write is in progress (0 fails immediately
   if runtime_fs_save_busy() is active). */
NSURL *TOTKSaveExportCreateZipWithTimeout(NSURL *saveDirURL,
                                          NSURL *destinationDirURL,
                                          NSDate *timestamp,
                                          uint32_t maxWaitMs,
                                          NSError **errorOut);

#if TARGET_OS_IPHONE
@interface TOTKUserProfileView : UIView
@property (nonatomic, readonly, getter=isCapturingGamepadInput) BOOL capturingGamepadInput;
- (instancetype)initWithFrame:(CGRect)frame onBack:(void (^)(void))onBack;
- (void)beginGamepadInputCapture;
- (void)endGamepadInputCapture;
- (void)reloadUsers;
- (void)exportSavesFromSourceView:(UIView *)sourceView;
@end
#endif
