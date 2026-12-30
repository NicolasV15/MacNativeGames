#pragma once
#import <Foundation/Foundation.h>
#include <stdint.h>
#include "picture_profile.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Preflight checks for iOS / iPadOS (SHELL_PORT-safe; zero Zelda-only runtime symbols):
   1. Seed pack unpacking free-space check: requires NSURLVolumeAvailableCapacityForImportantUsageKey >= pack*2.2 + 512MB.
   2. Gentle, non-blocking high-quality memory hint on <= 4 GiB devices. */

typedef struct {
    BOOL ok;                 /* YES when availableBytes >= requiredBytes (or capacity unavailable) */
    uint64_t packBytes;      /* Measured bytes of packPath (single file, split .000/.001... parts, or directory) */
    uint64_t requiredBytes;  /* ceil(packBytes * 2.2) + 512 MiB */
    uint64_t availableBytes; /* Available volume capacity reported by the OS */
} TOTKPreflightSpaceResult;

/* Computes the byte size of a single file, a directory tree of regular files, or split pack parts (<path>.000, .001, ...). */
uint64_t TOTKPreflightItemBytes(NSString *path);

/* Required free space for unpacking a pack of size `packBytes`: ceil(packBytes * 2.2) + 512 MiB. */
uint64_t TOTKPreflightRequiredBytesForPack(uint64_t packBytes);

/* Queries NSURLVolumeAvailableCapacityForImportantUsageKey (falling back to NSURLVolumeAvailableCapacityKey)
   for `destDirPath` or its nearest existing ancestor directory. */
BOOL TOTKPreflightAvailableBytesForPath(NSString *destDirPath, uint64_t *availableBytesOut);

/* Pure space evaluation helper: returns YES when availableBytes >= ceil(packBytes * 2.2) + 512 MiB;
   otherwise returns NO and populates `*warningMessageOut` with a localized bilingual message. */
BOOL TOTKPreflightEvaluateSeedPackSpace(uint64_t packBytes,
                                        uint64_t availableBytes,
                                        NSString **warningMessageOut,
                                        TOTKPreflightSpaceResult *resultOut);

/* Measures `packPath` (file, split parts, or directory), queries volume capacity at `destDirPath` using
   NSURLVolumeAvailableCapacityForImportantUsageKey, and checks free space >= pack*2.2 + 512 MiB. */
BOOL TOTKPreflightCheckSeedPackSpace(NSString *packPath,
                                     NSString *destDirPath,
                                     NSString **warningMessageOut,
                                     TOTKPreflightSpaceResult *resultOut);

/* Returns YES when the chosen picture profile / custom settings represent a memory-heavy preset. */
BOOL TOTKPreflightIsHeavyPicture(const pp_picture *pic, pp_profile profile, pp_metalfx metalfx, pp_game game);

/* Returns a gentle, non-blocking bilingual hint on <= 4 GiB devices when a heavy preset is selected; nil otherwise. */
NSString *TOTKPreflightLowMemoryWarningForPicture(const pp_picture *pic,
                                                  pp_profile profile,
                                                  pp_metalfx metalfx,
                                                  pp_game game);

/* Same check with an explicit physicalMemoryBytes argument for deterministic testing. */
NSString *TOTKPreflightLowMemoryWarningForPictureWithMemory(const pp_picture *pic,
                                                            pp_profile profile,
                                                            pp_metalfx metalfx,
                                                            pp_game game,
                                                            uint64_t physicalMemoryBytes);

#ifdef __cplusplus
}
#endif
