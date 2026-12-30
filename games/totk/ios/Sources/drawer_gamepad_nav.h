#import <UIKit/UIKit.h>

NS_ASSUME_NONNULL_BEGIN

/* Standalone gamepad navigation helper for the in-game quick settings drawer (iPhone / iPad).
   Attaches to an ordered array of UIControl rows and a dismiss callback, suppresses game-layer
   input via weak runtime_gamepad_text_capture() while active, and polls GCController on the main
   queue with debounce:
     - D-pad / left stick up & down: move focus highlight across rows (auto-scrolling UIScrollView)
     - D-pad / left stick left & right: adjust UISegmentedControl / UISlider / UISwitch and emit
       UIControlEventValueChanged
     - buttonA: activate UIButton or toggle UISwitch
     - buttonB: stop navigation, restore game input, and invoke onDismiss
   Weak-safe for SHELL_PORT builds with zero Zelda-only undefined symbols. */
@interface TOTKDrawerGamepadNav : NSObject

@property(nonatomic, readonly) NSInteger focusedIndex;
@property(nonatomic, readonly, getter=isActive) BOOL active;
@property(nonatomic, assign) float sliderStepFraction;   // default 0.05 (5% of [min, max])

- (instancetype)initWithControls:(NSArray<UIControl *> *)controls
                       onDismiss:(nullable void (^)(void))onDismiss NS_DESIGNATED_INITIALIZER;
- (instancetype)init NS_UNAVAILABLE;

/* Begin polling GCController on the main queue, apply focus highlight, and block game input. */
- (void)start;

/* Stop polling, clear focus highlight, and restore game input (idempotent). */
- (void)stop;

/* Stop polling and clear focus highlight without releasing runtime_gamepad_text_capture(1),
   used when handing off active gamepad input capture directly to another modal UI (e.g. TOTKUserProfileView). */
- (void)stopKeepingInputCapture;

/* Replace the navigable control list and refresh focus highlight. */
- (void)updateControls:(NSArray<UIControl *> *)controls;

/* Re-apply focus highlight on the currently focused control. */
- (void)refreshFocus;

/* Deterministic input step used by the main-queue poll timer and unit tests. */
- (void)handleInputUp:(BOOL)up
                 down:(BOOL)down
                 left:(BOOL)left
                right:(BOOL)right
              buttonA:(BOOL)buttonA
              buttonB:(BOOL)buttonB
            timestamp:(NSTimeInterval)now;

@end

NS_ASSUME_NONNULL_END
