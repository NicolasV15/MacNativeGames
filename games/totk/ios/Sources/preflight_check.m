#import "preflight_check.h"
#include "port_features.h"
#include "totk_ui_lang.h"
#include <limits.h>

static const uint64_t kPreflightMarginBytes = 512ULL * 1024ULL * 1024ULL;
static const uint64_t kPreflightLowMemoryCeilingBytes = 4ULL * 1024ULL * 1024ULL * 1024ULL;

static NSString *P(NSString *zh, NSString *en) { return totk_ui_zh() ? zh : en; }

static NSString *format_bytes(uint64_t bytes) {
    const double gib = 1024.0 * 1024.0 * 1024.0;
    const double mib = 1024.0 * 1024.0;
    if (bytes >= (uint64_t)gib) {
        return [NSString stringWithFormat:@"%.2f GB", (double)bytes / gib];
    }
    return [NSString stringWithFormat:@"%.0f MB", (double)bytes / mib];
}

uint64_t TOTKPreflightItemBytes(NSString *path) {
    if (!path.length) return 0;
    NSFileManager *fm = NSFileManager.defaultManager;
    BOOL isDir = NO;
    if ([fm fileExistsAtPath:path isDirectory:&isDir]) {
        if (!isDir) {
            NSDictionary *attrs = [fm attributesOfItemAtPath:path error:nil];
            return attrs ? attrs.fileSize : 0;
        }
        uint64_t total = 0;
        NSURL *dirURL = [NSURL fileURLWithPath:path isDirectory:YES];
        NSDirectoryEnumerator<NSURL *> *en =
            [fm enumeratorAtURL:dirURL
     includingPropertiesForKeys:@[NSURLIsRegularFileKey, NSURLFileSizeKey]
                        options:0
                   errorHandler:nil];
        for (NSURL *item in en) {
            NSNumber *isRegular = nil;
            if (![item getResourceValue:&isRegular forKey:NSURLIsRegularFileKey error:nil] || !isRegular.boolValue) {
                continue;
            }
            NSNumber *sz = nil;
            if ([item getResourceValue:&sz forKey:NSURLFileSizeKey error:nil] && sz) {
                uint64_t v = sz.unsignedLongLongValue;
                if (UINT64_MAX - total < v) return UINT64_MAX;
                total += v;
            }
        }
        return total;
    }

    /* Split pack parts: <path>.000, <path>.001, ... (as install_device.py push_seed writes them). */
    uint64_t splitTotal = 0;
    for (int i = 0; i < 1000; i++) {
        NSString *part = [path stringByAppendingFormat:@".%03d", i];
        BOOL partDir = NO;
        if (![fm fileExistsAtPath:part isDirectory:&partDir] || partDir) break;
        NSDictionary *attrs = [fm attributesOfItemAtPath:part error:nil];
        uint64_t v = attrs ? attrs.fileSize : 0;
        if (UINT64_MAX - splitTotal < v) return UINT64_MAX;
        splitTotal += v;
    }
    return splitTotal;
}

uint64_t TOTKPreflightRequiredBytesForPack(uint64_t packBytes) {
    /* ceil(packBytes * 2.2) + 512 MiB = 2*packBytes + ceil(packBytes / 5) + 512 MiB */
    if (packBytes > (UINT64_MAX - kPreflightMarginBytes) / 3ULL) {
        return UINT64_MAX;
    }
    uint64_t doubled = packBytes * 2ULL;
    uint64_t fifthCeil = (packBytes + 4ULL) / 5ULL;
    return doubled + fifthCeil + kPreflightMarginBytes;
}

BOOL TOTKPreflightAvailableBytesForPath(NSString *destDirPath, uint64_t *availableBytesOut) {
    if (availableBytesOut) *availableBytesOut = 0;
    NSFileManager *fm = NSFileManager.defaultManager;
    NSString *probe = destDirPath.length ? destDirPath : NSHomeDirectory();
    while (probe.length > 1 && ![fm fileExistsAtPath:probe]) {
        NSString *parent = [probe stringByDeletingLastPathComponent];
        if ([parent isEqualToString:probe]) break;
        probe = parent;
    }
    if (![fm fileExistsAtPath:probe]) return NO;

    NSURL *url = [NSURL fileURLWithPath:probe];
    NSNumber *cap = nil;
    NSError *err = nil;
    if ([url getResourceValue:&cap forKey:NSURLVolumeAvailableCapacityForImportantUsageKey error:&err] && cap != nil) {
        long long raw = cap.longLongValue;
        if (availableBytesOut) *availableBytesOut = raw > 0 ? (uint64_t)raw : 0;
        return YES;
    }
    cap = nil;
    if ([url getResourceValue:&cap forKey:NSURLVolumeAvailableCapacityKey error:nil] && cap != nil) {
        long long raw = cap.longLongValue;
        if (availableBytesOut) *availableBytesOut = raw > 0 ? (uint64_t)raw : 0;
        return YES;
    }
    return NO;
}

BOOL TOTKPreflightEvaluateSeedPackSpace(uint64_t packBytes,
                                        uint64_t availableBytes,
                                        NSString **warningMessageOut,
                                        TOTKPreflightSpaceResult *resultOut) {
    uint64_t required = TOTKPreflightRequiredBytesForPack(packBytes);
    BOOL ok = availableBytes >= required;
    if (resultOut) {
        resultOut->ok = ok;
        resultOut->packBytes = packBytes;
        resultOut->requiredBytes = required;
        resultOut->availableBytes = availableBytes;
    }
    if (ok) {
        if (warningMessageOut) *warningMessageOut = nil;
        return YES;
    }
    if (warningMessageOut) {
        NSString *needStr = format_bytes(required);
        NSString *availStr = format_bytes(availableBytes);
        *warningMessageOut = [NSString stringWithFormat:
            P(@"可用存储空间不足：解压着色器包需要至少 %@，当前可用 %@。请释放空间后再试。",
              @"Not enough free storage: unpacking the shader pack requires at least %@, but only %@ is available. Free up space and try again."),
            needStr, availStr];
    }
    return NO;
}

BOOL TOTKPreflightCheckSeedPackSpace(NSString *packPath,
                                     NSString *destDirPath,
                                     NSString **warningMessageOut,
                                     TOTKPreflightSpaceResult *resultOut) {
    uint64_t packBytes = TOTKPreflightItemBytes(packPath);
    uint64_t availableBytes = 0;
    if (!TOTKPreflightAvailableBytesForPath(destDirPath, &availableBytes)) {
        if (resultOut) {
            resultOut->ok = YES;
            resultOut->packBytes = packBytes;
            resultOut->requiredBytes = TOTKPreflightRequiredBytesForPack(packBytes);
            resultOut->availableBytes = 0;
        }
        if (warningMessageOut) *warningMessageOut = nil;
        return YES;
    }
    return TOTKPreflightEvaluateSeedPackSpace(packBytes, availableBytes, warningMessageOut, resultOut);
}

BOOL TOTKPreflightIsHeavyPicture(const pp_picture *pic, pp_profile profile, pp_metalfx metalfx, pp_game game) {
    if (profile == PP_QUALITY) return YES;
    if (metalfx == PP_MFX_SCREEN) return YES;

    pp_picture resolved;
    BOOL hasPic = NO;
    if (pic) {
        resolved = *pic;
        hasPic = YES;
    } else if (pp_profile_picture_for(profile, game, &resolved)) {
        hasPic = YES;
    }
    if (!hasPic) return NO;

    if (resolved.mode == PP_DOCKED) return YES;
    if (resolved.taa != 0) return YES;
    if (resolved.mfx_interp != 0) return YES;
    if (pp_scene_effective(&resolved, game) >= 1600) return YES;
    return NO;
}

NSString *TOTKPreflightLowMemoryWarningForPictureWithMemory(const pp_picture *pic,
                                                            pp_profile profile,
                                                            pp_metalfx metalfx,
                                                            pp_game game,
                                                            uint64_t physicalMemoryBytes) {
    if (physicalMemoryBytes == 0 || physicalMemoryBytes > kPreflightLowMemoryCeilingBytes) {
        return nil;
    }
    if (!TOTKPreflightIsHeavyPicture(pic, profile, metalfx, game)) {
        return nil;
    }
    double gb = (double)physicalMemoryBytes / (1024.0 * 1024.0 * 1024.0);
    return [NSString stringWithFormat:
        P(@"提示：当前设备内存约 %.1f GB，所选高画质设置可能会增加内存占用。您仍可继续游玩，如遇闪退建议改用“性能”或“省电”预设。",
          @"Tip: This device has about %.1f GB of RAM; the selected high-quality preset may increase memory pressure. You can still play, or switch to Performance or Economy if needed."),
        gb];
}

NSString *TOTKPreflightLowMemoryWarningForPicture(const pp_picture *pic,
                                                  pp_profile profile,
                                                  pp_metalfx metalfx,
                                                  pp_game game) {
    return TOTKPreflightLowMemoryWarningForPictureWithMemory(
        pic, profile, metalfx, game, NSProcessInfo.processInfo.physicalMemory);
}
