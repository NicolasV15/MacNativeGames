// Deterministic stress probe for totk_mfx.m 3-slot reservation (R2 M2):
// - Verifies mfx_frame_prepare reserves a free slot BEFORE writing P / X parameter buffers;
// - Verifies 3 in-flight slots cause a 4th prepare to return -1 WITHOUT clobbering any in-flight P or X;
// - Verifies delayed out-of-order completion (releasing slot 1 while slots 0 and 2 remain in flight) reuses only slot 1;
// - Verifies discard / mfx_frame_abort releases the reserved slot and leaves all other in-flight P / X untouched.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <MetalFX/MetalFX.h>
#include <stdio.h>
#include <string.h>
#include "nvn_counted.h"

id<MTLLibrary> mtl_counted_library(id<MTLDevice> dev, NSString *source, MTLCompileOptions *options, NSError **error) {
    return [dev newLibraryWithSource:source options:options error:error];
}
id<MTLRenderPipelineState> mtl_counted_render(id<MTLDevice> dev, MTLRenderPipelineDescriptor *descriptor, NSError **error) {
    return [dev newRenderPipelineStateWithDescriptor:descriptor error:error];
}
id<MTLComputePipelineState> mtl_counted_compute(id<MTLDevice> dev, id<MTLFunction> function, NSError **error) {
    return [dev newComputePipelineStateWithFunction:function error:error];
}

#include "totk_mfx.m"

static int g_failures;
static void check(const char *name, int ok, long long v) {
    printf("%s %s %lld\n", name, ok ? "ok" : "FAIL", v);
    g_failures += !ok;
}

static void make_cam(float c[84], float x) {
    const float near = 0.1f;
    memset(c, 0, 84 * sizeof *c);
    c[0] = 1; c[3] = -x; c[5] = 1; c[10] = 1;
    c[12] = 1; c[15] = -x; c[17] = 1; c[22] = -1; c[23] = -2 * near; c[26] = -1;
    c[47] = x; c[56] = near; c[57] = 1000.0f; c[62] = 1.0f; c[70] = (float)(M_PI / 2);
}

static void feed_frame(id<MTLDevice> dev, id<MTLTexture> depth, float x, float alt_x, double obj_dx) {
    (void)mfx_scene_target(dev, 128, 128, MTLPixelFormatBGRA8Unorm_sRGB, 0);
    (void)mfx_ui_target(dev, 128, 128);
    mfx_note_scene();
    mfx_note_depth(depth);
    float cam[84], cam_alt[84];
    make_cam(cam, x);
    make_cam(cam_alt, alt_x);
    mfx_note_camera(cam, 84);
#ifdef MFX_MOVING
    mfx_note_camera_alt(cam_alt);
    double step[16] = { 1, 0, 0, obj_dx,  0, 1, 0, 0,  0, 0, 1, 0,  0, 0, 0, 1 };
    int obj_cam = 0;
    double lo[3] = { x, 0, -10 }, hi[3] = { x, 0, -10 };
    mfx_note_objects(step, &obj_cam, lo, hi, 1);
#else
    (void)cam_alt; (void)obj_dx;
#endif
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) return 77;
        if (![MTLFXFrameInterpolatorDescriptor supportsMetal4FX:dev]) return 77;

        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float width:128 height:128 mipmapped:NO];
        td.storageMode = MTLStorageModePrivate; td.usage = MTLTextureUsageShaderRead;
        id<MTLTexture> depth = [dev newTextureWithDescriptor:td];
        id<MTL4CommandAllocator> alloc[MFX_OUT];
        id<MTL4CommandBuffer> cb[MFX_OUT];
        for (int i = 0; i < MFX_OUT; i++) {
            alloc[i] = [dev newCommandAllocator];
            cb[i] = [dev newCommandBuffer];
        }

        // Frame 0: seed history (returns -1).
        feed_frame(dev, depth, 0.0f, 0.0f, -0.1);
        int s_init = mfx_frame_prepare(1.0 / 30.0);
        check("seed_frame_returns_neg1", s_init == -1, s_init);

        // Frames 1..3: fill all 3 slots without releasing (simulates 3 submissions still in flight on GPU).
        int slots[MFX_OUT];
        uint8_t snap[MFX_OUT][1024];
        for (int k = 0; k < MFX_OUT; k++) {
            g.pdepth_frame = g.frames;   // simulate previous frame's depth available so mov_fill populates X
            feed_frame(dev, depth, 0.25f * (k + 1), 0.1f * (k + 1), -0.2 * (k + 1));
            int s = mfx_frame_prepare(1.0 / 30.0);
            slots[k] = s;
            check("fill_slot_valid", s >= 0 && s < MFX_OUT && atomic_load(&g.slot_busy[s]) == 1, s);
#ifdef MFX_MOVING
            check("fill_slot_populated_x", g.mov_on == 1, g.mov_on);
#endif
            memcpy(snap[s], g.mv_par[s].contents, sizeof snap[s]);
            [alloc[s] reset];
            [cb[s] beginCommandBufferWithAllocator:alloc[s]];
            NSArray *res = mfx_frame_encode(cb[s], s, nil, 0);
            [cb[s] endCommandBuffer];
            check("fill_slot_encoded", res.count == 9 && g.reserved_slot == -1, (long long)res.count);
        }
        check("three_distinct_slots", slots[0] != slots[1] && slots[1] != slots[2] && slots[0] != slots[2],
              slots[0] * 100 + slots[1] * 10 + slots[2]);

        // Frame 4: all 3 slots are in flight -> prepare MUST return -1 and leave ALL 3 P/X buffers untouched!
        g.pdepth_frame = g.frames;
        feed_frame(dev, depth, 1.5f, 0.9f, -0.9);
        int s_full = mfx_frame_prepare(1.0 / 30.0);
        check("full_returns_neg1", s_full == -1, s_full);
        int intact_full = 1;
        for (int i = 0; i < MFX_OUT; i++) intact_full &= memcmp(snap[i], g.mv_par[i].contents, sizeof snap[i]) == 0;
        check("full_no_px_clobber", intact_full == 1, intact_full);

        // Out-of-order delayed completion: release ONLY slots[1] while slots[0] and slots[2] stay in flight.
        int free_s = slots[1], keep0 = slots[0], keep2 = slots[2];
        mfx_slot_release(free_s);
        check("release_only_middle", atomic_load(&g.slot_busy[free_s]) == 0 &&
              atomic_load(&g.slot_busy[keep0]) == 1 && atomic_load(&g.slot_busy[keep2]) == 1, free_s);

        // Re-seed after busy drop, then prepare next frame -> MUST pick free_s and NEVER touch keep0 / keep2.
        feed_frame(dev, depth, 2.0f, 1.0f, -0.3);
        check("reseed_after_busy", mfx_frame_prepare(1.0 / 30.0) == -1, 0);
        g.pdepth_frame = g.frames;
        feed_frame(dev, depth, 2.25f, 1.1f, -0.4);
        int s_reused = mfx_frame_prepare(1.0 / 30.0);
        check("reuses_only_released_slot", s_reused == free_s && atomic_load(&g.slot_busy[free_s]) == 1, s_reused);
        check("inflight_preserved_on_reuse",
              memcmp(snap[keep0], g.mv_par[keep0].contents, sizeof snap[keep0]) == 0 &&
              memcmp(snap[keep2], g.mv_par[keep2].contents, sizeof snap[keep2]) == 0, s_reused);

        // Discard / abort on s_reused -> releases free_s immediately, leaves keep0 and keep2 busy and untouched.
        mfx_frame_abort();
        check("abort_releases_reserved_slot",
              atomic_load(&g.slot_busy[free_s]) == 0 && g.reserved_slot == -1 &&
              atomic_load(&g.slot_busy[keep0]) == 1 && atomic_load(&g.slot_busy[keep2]) == 1, free_s);
#ifdef MFX_MOVING
        check("abort_clears_mov_prev_ok", g.mov.prev_ok == 0, g.mov.prev_ok);
#endif
        check("inflight_preserved_on_abort",
              memcmp(snap[keep0], g.mv_par[keep0].contents, sizeof snap[keep0]) == 0 &&
              memcmp(snap[keep2], g.mv_par[keep2].contents, sizeof snap[keep2]) == 0, 1);

        // Re-seed and encode once more on free_s, then drain all slots.
        feed_frame(dev, depth, 2.5f, 1.2f, -0.2);
        check("reseed_after_abort", mfx_frame_prepare(1.0 / 30.0) == -1, 0);
        g.pdepth_frame = g.frames;
        feed_frame(dev, depth, 2.75f, 1.3f, -0.5);
        int s_again = mfx_frame_prepare(1.0 / 30.0);
        check("reuse_after_abort_picks_free", s_again == free_s, s_again);
        [alloc[s_again] reset];
        [cb[s_again] beginCommandBufferWithAllocator:alloc[s_again]];
        NSArray *res2 = mfx_frame_encode(cb[s_again], s_again, nil, 0);
        [cb[s_again] endCommandBuffer];
        check("encode_after_abort_ok", res2.count == 9 && g.reserved_slot == -1, (long long)res2.count);
        check("inflight_still_preserved",
              memcmp(snap[keep0], g.mv_par[keep0].contents, sizeof snap[keep0]) == 0 &&
              memcmp(snap[keep2], g.mv_par[keep2].contents, sizeof snap[keep2]) == 0, 1);

        mfx_slot_release(keep0);
        mfx_slot_release(keep2);
        mfx_slot_release(s_again);
        check("all_slots_idle_at_end",
              atomic_load(&g.slot_busy[0]) == 0 && atomic_load(&g.slot_busy[1]) == 0 && atomic_load(&g.slot_busy[2]) == 0, 0);
        return g_failures ? 1 : 0;
    }
}
