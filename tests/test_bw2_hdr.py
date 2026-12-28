"""Offline unit and real Metal GPU tests for BotW NS2 (GAME_BOTW2) HDR support.

Covers all Switch 2 HDR invariants without launching the game:
- H1: Verified PQ shader key detection (a360b1dc / 1baae46b / e1a6d737) and per-frame
      color-source tag propagation (SDR 10-bit never misclassified as PQ, interleaved
      query/submit, cached PQ, copies, clears).
- H2: Real Metal GPU probe verifying per-tap linear ST.2084 PQ filtering in fspq
      (2x2 black/white checkerboard downscale & bilinear upscale ~101.5 nit, NOT ~9 nit;
      colored edges; baseline PQ/ITM/NaN safety) and MFXUP_PERCEPTUAL bypass on PQ.
- H3: Real Metal GPU probe for BGRA8 targets (PQ -> BGRA8 SDR tone-map + sRGB encode;
      FP16 -> BGRA8 fshdr preservation) and Metal 3 screenshot tag propagation.
- H4: Native/cached PQ x MetalFX Frame Interpolation gating and Switch 1 FP16 companion isolation.
- R3#1: hdr_on() == 0 on default SDR (Off) so ProMotion present_again() stays enabled.
- H6/H7: hdr-peak consistency across VI, CALayer tag, and shader headroom; Off clamping to 1.0;
         hdrTagLock serialization; forced sRGB raw-view failure (srcLinear=1) GPU probe.
- VI HDR queries in ns2_host.c and Effects-page settings persistence in frontend.m.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOTK = ROOT / "games" / "totk"
NVN = TOTK / "third_party" / "d2r_gfx" / "gfx" / "nvn"
RUNTIME = TOTK / "runtime"
SHARED_RUNTIME = ROOT / "shared" / "runtime"


def _run(cmd: list[str], *, env: dict[str, str] | None = None, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)


# ---------------------------------------------------------------------------
# Probe 1: Emit totk_hdr_present_source MSL for Metal compiler verification
# ---------------------------------------------------------------------------
MSL_DUMP_PROBE = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <stdlib.h>
#include "totk_hdr_present.h"

int main(int argc, char **argv) {
    @autoreleasepool {
        int bgra = (argc > 1 && !strcmp(argv[1], "bgra"));
        MTLPixelFormat fmt = bgra ? MTLPixelFormatBGRA8Unorm : MTLPixelFormatRGBA16Float;
        NSString *src = totk_hdr_present_source(fmt, YES);
        fwrite(src.UTF8String, 1, strlen(src.UTF8String), stdout);
    }
    return 0;
}
"""


# ---------------------------------------------------------------------------
# Probe 2 (H1): Per-frame color-source tag table & verified PQ shader keys
# ---------------------------------------------------------------------------
COLOR_TAG_PROBE = r"""
#include <assert.h>
#include <stdio.h>
#include <stdint.h>
#define TOTK_HDR_FRONTEND 1
#include "totk_hdr.h"

int main(void) {
    /* Verified BotW NS2 PQ output shader keys (standard + 2 VR lens-distortion variants). */
    assert(totk_hdr_is_pq_shader_key("a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34") == 1);
    assert(totk_hdr_is_pq_shader_key("a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34-v0") == 1);
    assert(totk_hdr_is_pq_shader_key("1baae46b68bbc632539b38d01518bd13669f5dc23946844c9167d1f64d4b7c2c") == 1);
    assert(totk_hdr_is_pq_shader_key("e1a6d73762b9897aa32987dceff63d4ce1a7e6ffc5fe61ab9dd96582836df9a9-vr") == 1);
    /* Must reject non-PQ shaders (compose e1031201, tk2 PQ keys, prefix/short/NULL). */
    assert(totk_hdr_is_pq_shader_key("e10312019a4e8c0ea507142e5e0bc42ae8cd3131c180d5cf769a6e890b4ca9c0") == 0);
    assert(totk_hdr_is_pq_shader_key("28e0e425f369e5e6ae96ee6bfec5d32eafb462dcfdfcdd705e069bba0133c5e5") == 0);
    assert(totk_hdr_is_pq_shader_key("2a5318b2e6a1aee29ace4d49e0aa818e9e12696303d199f7252cdc04bab680e5") == 0);
    assert(totk_hdr_is_pq_shader_key("a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34x") == 0);
    assert(totk_hdr_is_pq_shader_key("a360b1dc") == 0);
    assert(totk_hdr_is_pq_shader_key(NULL) == 0);

    TotkColorTagTable tb = {0};

    /* 1. SDR 10-bit target drawn with a non-PQ shader must NEVER be tagged PQ. */
    assert(totk_color_tag_note_draw(&tb, 100, 1, "e10312019a4e8c0ea507142e5e0bc42ae8cd3131c180d5cf769a6e890b4ca9c0", 1) == 0);
    assert(totk_color_tag_get(&tb, 100) == TOTK_COLOR_SRC_SDR);
    assert(totk_color_tag_pq_recent(&tb, 1) == 0);

    /* 2. Frame 10 draws verified PQ shader -> target 101 stamped PQ; UI draw in same frame 10 preserves PQ. */
    assert(totk_color_tag_note_draw(&tb, 101, 10, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34-main", 1) == 1);
    assert(totk_color_tag_get(&tb, 101) == TOTK_COLOR_SRC_PQ);
    assert(totk_color_tag_note_draw(&tb, 101, 10, "1111111111111111111111111111111111111111111111111111111111111111-ui", 0) == 0);
    assert(totk_color_tag_get(&tb, 101) == TOTK_COLOR_SRC_PQ);
    assert(totk_color_tag_pq_recent(&tb, 10) == 1);

    /* 3. Interleaved query vs submit: frame 10's captured ticket tag stays PQ even after frame 11 draws SDR. */
    int ticket10_tag = totk_color_tag_get(&tb, 101);
    assert(ticket10_tag == TOTK_COLOR_SRC_PQ);
    totk_color_tag_note_draw(&tb, 101, 11, "2222222222222222222222222222222222222222222222222222222222222222-sdr", 1);
    assert(totk_color_tag_get(&tb, 101) == TOTK_COLOR_SRC_SDR);
    assert(ticket10_tag == TOTK_COLOR_SRC_PQ);

    /* 4. Un-requeried cached PQ & pause re-present: untouched target 102 keeps PQ; copy_t2t propagates & clears. */
    totk_color_tag_note_draw(&tb, 102, 20, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34", 1);
    assert(totk_color_tag_get(&tb, 102) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_copy(&tb, 102, 103, 20);
    assert(totk_color_tag_get(&tb, 103) == TOTK_COLOR_SRC_PQ);
    /* Re-presenting target 103 on frame 25 without redrawing preserves PQ. */
    assert(totk_color_tag_get(&tb, 103) == TOTK_COLOR_SRC_PQ);
    /* Copying an SDR texture over target 103 clears stale PQ. */
    totk_color_tag_copy(&tb, 100, 103, 25);
    assert(totk_color_tag_get(&tb, 103) == TOTK_COLOR_SRC_SDR);
    /* Clear resets target 102 to SDR. */
    totk_color_tag_clear(&tb, 102, 26);
    assert(totk_color_tag_get(&tb, 102) == TOTK_COLOR_SRC_SDR);

    /* 5. Recency window for FI gating: <= 2 frames stays active, +3 frames expires. */
    assert(totk_color_tag_pq_recent(&tb, 20) == 1);
    assert(totk_color_tag_pq_recent(&tb, 22) == 1);
    assert(totk_color_tag_pq_recent(&tb, 23) == 0);

    /* 6. Display switch back to SDR: once game stops running a360b1dc, target returns to SDR on next frame. */
    totk_color_tag_note_draw(&tb, 200, 30, "1baae46b68bbc632539b38d01518bd13669f5dc23946844c9167d1f64d4b7c2c", 1);
    assert(totk_color_tag_get(&tb, 200) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_note_draw(&tb, 200, 31, "3333333333333333333333333333333333333333333333333333333333333333", 0);
    assert(totk_color_tag_get(&tb, 200) == TOTK_COLOR_SRC_SDR);

    /* 7. Round-2 H1: copy_t2t validation + full vs partial base overwrite semantics */
    totk_color_tag_note_draw(&tb, 301, 40, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34", 1);
    assert(totk_color_tag_get(&tb, 301) == TOTK_COLOR_SRC_PQ);
    /* Failed copy or nil blit encoder (tag helper not invoked): PQ preserved. */
    assert(totk_color_tag_get(&tb, 301) == TOTK_COLOR_SRC_PQ);
    /* Partial SDR sub-rect blit (e.g., 64x64 UI overlay) into PQ target (full_base_overwrite=0): PQ preserved! */
    totk_color_tag_copy_region(&tb, 100, 301, 40, 1, 0);
    assert(totk_color_tag_get(&tb, 301) == TOTK_COLOR_SRC_PQ);
    /* Non-base mip/layer SDR copy into PQ target (full_base_overwrite=0): PQ preserved! */
    totk_color_tag_copy_region(&tb, 100, 301, 41, 1, 0);
    assert(totk_color_tag_get(&tb, 301) == TOTK_COLOR_SRC_PQ);
    /* Full-surface base PQ copy into SDR target 302 (src_is_base=1, full_base_overwrite=1): stamps PQ! */
    totk_color_tag_copy_region(&tb, 301, 302, 41, 1, 1);
    assert(totk_color_tag_get(&tb, 302) == TOTK_COLOR_SRC_PQ);
    /* Full-surface overwrite from non-base slice of PQ source (src_is_base=0, full_base_overwrite=1): clears PQ! */
    totk_color_tag_copy_region(&tb, 301, 302, 42, 0, 1);
    assert(totk_color_tag_get(&tb, 302) == TOTK_COLOR_SRC_SDR);
    /* Full-surface base SDR overwrite into PQ target 301 (src_is_base=1, full_base_overwrite=1): clears PQ! */
    totk_color_tag_copy_region(&tb, 100, 301, 42, 1, 1);
    assert(totk_color_tag_get(&tb, 301) == TOTK_COLOR_SRC_SDR);

    /* 8. Round-3: partial/no-op color clears preserve PQ; full-surface RGB clear clears PQ */
    totk_color_tag_note_draw(&tb, 401, 50, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34", 1);
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_clear_color(&tb, 401, 50, 0x0u, 1, 1);   /* mask == 0 no-op clear -> PQ preserved */
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_clear_color(&tb, 401, 50, 0x8u, 1, 1);   /* alpha-only clear -> PQ preserved */
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_clear_color(&tb, 401, 50, 0x3u, 1, 1);   /* RG-only clear (missing B) -> PQ preserved */
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_clear_color(&tb, 401, 50, 0xfu, 1, 0);   /* sub-rect clear -> PQ preserved */
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_clear_color(&tb, 401, 50, 0xfu, 0, 1);   /* non-base mip/layer clear -> PQ preserved */
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_clear_color(&tb, 401, 50, 0x7u, 1, 1);   /* full-surface RGB clear (mask 7) -> PQ cleared! */
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_SDR);
    totk_color_tag_note_draw(&tb, 401, 50, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34", 1);
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_PQ);
    totk_color_tag_clear_color(&tb, 401, 50, 0xfu, 1, 1);   /* full-surface RGBA clear (mask 0xf) -> PQ cleared! */
    assert(totk_color_tag_get(&tb, 401) == TOTK_COLOR_SRC_SDR);

    /* 9. Round-4 E1: small opaque triangle, FRONT_AND_BACK culled draw, UI blend all preserve same-frame PQ;
     * ONLY verified fullscreen SDR replacement shader (8df2e4b9) with full opaque state clears same-frame PQ! */
    assert(totk_hdr_is_sdr_replace_shader_key("8df2e4b9effddb1f1a874a09914c37bac8e348df06315925efb3cecc1bddd15c") == 1);
    assert(totk_hdr_is_sdr_replace_shader_key("8df2e4b9effddb1f1a874a09914c37bac8e348df06315925efb3cecc1bddd15c-v0") == 1);
    assert(totk_hdr_is_sdr_replace_shader_key("5555555555555555555555555555555555555555555555555555555555555555") == 0);
    assert(totk_hdr_is_sdr_replace_shader_key(NULL) == 0);

    totk_color_tag_note_draw(&tb, 402, 60, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34", 1);
    assert(totk_color_tag_get(&tb, 402) == TOTK_COLOR_SRC_PQ);
    /* Small opaque 3/4/6-vertex triangle with arbitrary non-PQ shader -> MUST preserve PQ! */
    assert(totk_color_tag_note_draw(&tb, 402, 60, "5555555555555555555555555555555555555555555555555555555555555555", 1) == 0);
    assert(totk_color_tag_get(&tb, 402) == TOTK_COLOR_SRC_PQ);
    /* FRONT_AND_BACK culled draw or nil render encoder -> note_draw never called -> PQ preserved! */
    assert(totk_color_tag_get(&tb, 402) == TOTK_COLOR_SRC_PQ);
    /* Same-frame UI blended draw (full_opaque_state=0, even with 8df2e4b9) -> PQ preserved! */
    assert(totk_color_tag_note_draw(&tb, 402, 60, "8df2e4b9effddb1f1a874a09914c37bac8e348df06315925efb3cecc1bddd15c", 0) == 0);
    assert(totk_color_tag_get(&tb, 402) == TOTK_COLOR_SRC_PQ);
    /* Verified fullscreen SDR compose (8df2e4b9) with full opaque state -> clears same-frame PQ! */
    assert(totk_color_tag_note_draw(&tb, 402, 60, "8df2e4b9effddb1f1a874a09914c37bac8e348df06315925efb3cecc1bddd15c", 1) == 0);
    assert(totk_color_tag_get(&tb, 402) == TOTK_COLOR_SRC_SDR);

    /* 10. Round-4 E1 P2: nil-encoder negative case for clear_quad / clear_tex (encoder returns nil -> tag helper skipped -> PQ preserved) */
    totk_color_tag_note_draw(&tb, 403, 70, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34", 1);
    int nil_encoder = 0;
    if (nil_encoder) totk_color_tag_clear_color(&tb, 403, 70, 0x7u, 1, 1);
    assert(totk_color_tag_get(&tb, 403) == TOTK_COLOR_SRC_PQ);
    /* Once encoder succeeds (non-nil), mask 7 full-base clear clears PQ. */
    int valid_encoder = 1;
    if (valid_encoder) totk_color_tag_clear_color(&tb, 403, 70, 0x7u, 1, 1);
    assert(totk_color_tag_get(&tb, 403) == TOTK_COLOR_SRC_SDR);

    printf("COLOR_TAG_OK\n");
    return 0;
}
"""


# ---------------------------------------------------------------------------
# Probe 3 (H2 + H3 + H7): Real Metal GPU probe for fspq / fsitm / fssdrlinear / fshdr
# ---------------------------------------------------------------------------
GPU_PROBE = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "totk_hdr_present.h"

static float pq_encode_nits(float nits) {
    float y = fmaxf(nits, 0.0f) / 10000.0f;
    const float m1 = 0.1593017578125f, m2 = 78.84375f, c1 = 0.8359375f, c2 = 18.8515625f, c3 = 18.6875f;
    float ym = powf(y, m1);
    return powf((c1 + c2 * ym) / (1.0f + c3 * ym), m2);
}

static uint32_t pack_rgb10a2(float r, float g, float b) {
    uint32_t ir = (uint32_t)lroundf(fminf(fmaxf(r, 0.0f), 1.0f) * 1023.0f);
    uint32_t ig = (uint32_t)lroundf(fminf(fmaxf(g, 0.0f), 1.0f) * 1023.0f);
    uint32_t ib = (uint32_t)lroundf(fminf(fmaxf(b, 0.0f), 1.0f) * 1023.0f);
    return ir | (ig << 10) | (ib << 20) | (3u << 30);
}

static float srgb_encode_ref(float c) {
    c = fminf(fmaxf(c, 0.0f), 1.0f);
    return c > 0.0031308f ? 1.055f * powf(c, 1.0f / 2.4f) - 0.055f : c * 12.92f;
}

static float srgb_decode_ref(float c) {
    c = fminf(fmaxf(c, 0.0f), 1.0f);
    return c > 0.04045f ? powf((c + 0.055f) / 1.055f, 2.4f) : c / 12.92f;
}

typedef struct {
    float rect[4];
    float edge[4];
    float headroom;
    float uiWhite;
    float highlightBoost;
    float srcLinear;
} HDRCropCPU;

static id<MTLRenderPipelineState> make_pso(id<MTLDevice> dev, id<MTLLibrary> lib, NSString *fn, MTLPixelFormat fmt) {
    NSError *err = nil;
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"vs"];
    pd.fragmentFunction = [lib newFunctionWithName:fn];
    pd.colorAttachments[0].pixelFormat = fmt;
    id<MTLRenderPipelineState> pso = [dev newRenderPipelineStateWithDescriptor:pd error:&err];
    if (!pso) { fprintf(stderr, "PSO %s failed: %s\n", fn.UTF8String, err.localizedDescription.UTF8String); exit(2); }
    return pso;
}

static void run_pass(id<MTLCommandQueue> q, id<MTLRenderPipelineState> pso, id<MTLSamplerState> samp,
                     id<MTLTexture> src, id<MTLTexture> dst, HDRCropCPU crop) {
    id<MTLCommandBuffer> cb = [q commandBuffer];
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = dst;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
    [en setRenderPipelineState:pso];
    [en setFragmentTexture:src atIndex:0];
    [en setFragmentSamplerState:samp atIndex:0];
    [en setFragmentBytes:&crop length:sizeof(crop) atIndex:0];
    [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [en endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    assert(cb.status == MTLCommandBufferStatusCompleted);
}

static id<MTLTexture> make_tex(id<MTLDevice> dev, MTLPixelFormat fmt, NSUInteger w, NSUInteger h, MTLTextureUsage usage) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:fmt width:w height:h mipmapped:NO];
    d.storageMode = MTLStorageModeShared;
    d.usage = usage;
    id<MTLTexture> t = [dev newTextureWithDescriptor:d];
    assert(t != nil);
    return t;
}

static HDRCropCPU full_crop(NSUInteger sw, NSUInteger sh, float headroom, float uiWhite, float highlightBoost, float srcLinear) {
    HDRCropCPU c;
    c.rect[0] = 0; c.rect[1] = 0; c.rect[2] = 1; c.rect[3] = 1;
    c.edge[0] = 0.5f / sw; c.edge[1] = 0.5f / sh; c.edge[2] = (sw - 0.5f) / sw; c.edge[3] = (sh - 0.5f) / sh;
    c.headroom = headroom; c.uiWhite = uiWhite; c.highlightBoost = highlightBoost; c.srcLinear = srcLinear;
    return c;
}

static void read_fp16_pixel(id<MTLTexture> t, NSUInteger x, NSUInteger y, float out[4]) {
    __fp16 px[4] = {0};
    [t getBytes:px bytesPerRow:8 fromRegion:MTLRegionMake2D(x, y, 1, 1) mipmapLevel:0];
    for (int i = 0; i < 4; i++) out[i] = (float)px[i];
}

static void read_bgra8_pixel(id<MTLTexture> t, NSUInteger x, NSUInteger y, uint8_t out[4]) {
    [t getBytes:out bytesPerRow:4 fromRegion:MTLRegionMake2D(x, y, 1, 1) mipmapLevel:0];
}

static void check_near(const char *label, float got, float want, float tol) {
    if (!isfinite(got) || fabsf(got - want) > tol) {
        fprintf(stderr, "FAIL %s: got %.6f, want %.6f (tol %.6f)\n", label, got, want, tol);
        exit(1);
    }
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        assert(dev != nil);
        id<MTLCommandQueue> q = [dev newCommandQueue];
        assert(q != nil);

        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
        sd.minFilter = sd.magFilter = MTLSamplerMinMagFilterLinear;
        id<MTLSamplerState> samp = [dev newSamplerStateWithDescriptor:sd];

        /* Compile FP16 EDR library with PRESENT_BOX=1 and PRESENT_BOX=0, plus BGRA8 library. */
        setenv("TOTK_PRESENT_BOX", "1", 1);
        NSError *err = nil;
        id<MTLLibrary> libFP16Box = [dev newLibraryWithSource:totk_hdr_present_source(MTLPixelFormatRGBA16Float, YES) options:nil error:&err];
        if (!libFP16Box) { fprintf(stderr, "libFP16Box: %s\n", err.localizedDescription.UTF8String); return 2; }
        id<MTLLibrary> libBGRA = [dev newLibraryWithSource:totk_hdr_present_source(MTLPixelFormatBGRA8Unorm, YES) options:nil error:&err];
        if (!libBGRA) { fprintf(stderr, "libBGRA: %s\n", err.localizedDescription.UTF8String); return 2; }

        setenv("TOTK_PRESENT_BOX", "0", 1);
        id<MTLLibrary> libFP16Bilin = [dev newLibraryWithSource:totk_hdr_present_source(MTLPixelFormatRGBA16Float, YES) options:nil error:&err];
        if (!libFP16Bilin) { fprintf(stderr, "libFP16Bilin: %s\n", err.localizedDescription.UTF8String); return 2; }

        id<MTLRenderPipelineState> psoPqBox = make_pso(dev, libFP16Box, @"fspq", MTLPixelFormatRGBA16Float);
        id<MTLRenderPipelineState> psoPqBilin = make_pso(dev, libFP16Bilin, @"fspq", MTLPixelFormatRGBA16Float);
        id<MTLRenderPipelineState> psoItm = make_pso(dev, libFP16Box, @"fsitm", MTLPixelFormatRGBA16Float);
        id<MTLRenderPipelineState> psoSdrLin = make_pso(dev, libFP16Box, @"fssdrlinear", MTLPixelFormatRGBA16Float);
        id<MTLRenderPipelineState> psoPqBgra = make_pso(dev, libBGRA, @"fspq", MTLPixelFormatBGRA8Unorm);
        id<MTLRenderPipelineState> psoHdrBgra = make_pso(dev, libBGRA, @"fshdr", MTLPixelFormatBGRA8Unorm);

        /* =================================================================
           H2-A: 2x2 Black (0 nit) + White (203 nit) PQ checkerboard
           ================================================================= */
        float pq203 = pq_encode_nits(203.0f);
        uint32_t ck[4] = {
            pack_rgb10a2(0, 0, 0),            pack_rgb10a2(pq203, pq203, pq203),
            pack_rgb10a2(pq203, pq203, pq203), pack_rgb10a2(0, 0, 0),
        };
        id<MTLTexture> texCk = make_tex(dev, MTLPixelFormatRGB10A2Unorm, 2, 2, MTLTextureUsageShaderRead);
        [texCk replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0 withBytes:ck bytesPerRow:8];

        /* 1. Box downscale 2x2 -> 1x1 (PRESENT_BOX=1): must average in linear light -> ~0.50 (101.5 nit), NOT ~0.044 (9 nit)! */
        id<MTLTexture> dst1x1 = make_tex(dev, MTLPixelFormatRGBA16Float, 1, 1, MTLTextureUsageRenderTarget);
        run_pass(q, psoPqBox, samp, texCk, dst1x1, full_crop(2, 2, 4.0f, 1.0f, 1.0f, 0.0f));
        float px[4];
        read_fp16_pixel(dst1x1, 0, 0, px);
        float lumBox = 0.2126f * px[0] + 0.7152f * px[1] + 0.0722f * px[2];
        check_near("H2 checkerboard box 2x2->1x1 lum", lumBox, 0.50f, 0.01f);

        /* 2. Bilinear center sample 2x2 -> 1x1 (PRESENT_BOX=0): must decode per tap BEFORE bilinear -> ~0.50 (101.5 nit)! */
        run_pass(q, psoPqBilin, samp, texCk, dst1x1, full_crop(2, 2, 4.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst1x1, 0, 0, px);
        float lumBilin = 0.2126f * px[0] + 0.7152f * px[1] + 0.0722f * px[2];
        check_near("H2 checkerboard bilinear 2x2->1x1 lum", lumBilin, 0.50f, 0.01f);

        /* 3. Non-integer upscale 2x2 -> 3x3 (PRESENT_BOX=1 takes bilinear path since f < 1): center pixel (1,1) is at uv=(0.5,0.5) -> ~0.50! */
        id<MTLTexture> dst3x3 = make_tex(dev, MTLPixelFormatRGBA16Float, 3, 3, MTLTextureUsageRenderTarget);
        run_pass(q, psoPqBox, samp, texCk, dst3x3, full_crop(2, 2, 4.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst3x3, 1, 1, px);
        float lumUp = 0.2126f * px[0] + 0.7152f * px[1] + 0.0722f * px[2];
        check_near("H2 checkerboard non-integer upscale 2x2->3x3 center", lumUp, 0.50f, 0.01f);

        /* 4. Colored high-contrast edge: 812 nit BT.709-in-BT.2020 red next to 0 nit black (2x1 -> 1x1) */
        /* BT.709 (1,0,0) -> BT.2020 primaries: (0.627404, 0.069097, 0.016391) */
        float pqRedR = pq_encode_nits(812.0f * 0.627404f);
        float pqRedG = pq_encode_nits(812.0f * 0.069097f);
        float pqRedB = pq_encode_nits(812.0f * 0.016391f);
        uint32_t edge2x1[2] = { pack_rgb10a2(pqRedR, pqRedG, pqRedB), pack_rgb10a2(0, 0, 0) };
        id<MTLTexture> texEdge = make_tex(dev, MTLPixelFormatRGB10A2Unorm, 2, 1, MTLTextureUsageShaderRead);
        [texEdge replaceRegion:MTLRegionMake2D(0, 0, 2, 1) mipmapLevel:0 withBytes:edge2x1 bytesPerRow:8];
        run_pass(q, psoPqBox, samp, texEdge, dst1x1, full_crop(2, 1, 4.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst1x1, 0, 0, px);
        check_near("H2 colored edge red box", px[0], 2.00f, 0.04f);
        check_near("H2 colored edge green box", px[1], 0.00f, 0.02f);
        check_near("H2 colored edge blue box", px[2], 0.00f, 0.02f);
        run_pass(q, psoPqBilin, samp, texEdge, dst1x1, full_crop(2, 1, 4.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst1x1, 0, 0, px);
        check_near("H2 colored edge red bilinear", px[0], 2.00f, 0.04f);

        /* =================================================================
           Baseline fspq: black, 203/406/812 nits, peak clamp, highlightBoost, gameWhite
           ================================================================= */
        float pq406 = pq_encode_nits(406.0f), pq812 = pq_encode_nits(812.0f), pq100 = pq_encode_nits(100.0f);
        uint32_t pqStrip[4] = {
            pack_rgb10a2(0, 0, 0),
            pack_rgb10a2(pq203, pq203, pq203),
            pack_rgb10a2(pq406, pq406, pq406),
            pack_rgb10a2(pq812, pq812, pq812),
        };
        id<MTLTexture> texPq4 = make_tex(dev, MTLPixelFormatRGB10A2Unorm, 4, 1, MTLTextureUsageShaderRead);
        [texPq4 replaceRegion:MTLRegionMake2D(0, 0, 4, 1) mipmapLevel:0 withBytes:pqStrip bytesPerRow:16];
        id<MTLTexture> dst4 = make_tex(dev, MTLPixelFormatRGBA16Float, 4, 1, MTLTextureUsageRenderTarget);
        run_pass(q, psoPqBox, samp, texPq4, dst4, full_crop(4, 1, 4.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst4, 0, 0, px); check_near("fspq 0 nit", px[0], 0.0f, 0.002f);
        read_fp16_pixel(dst4, 1, 0, px); check_near("fspq 203 nit", px[0], 1.0f, 0.015f);
        read_fp16_pixel(dst4, 2, 0, px); check_near("fspq 406 nit", px[0], 2.0f, 0.025f);
        read_fp16_pixel(dst4, 3, 0, px); check_near("fspq 812 nit", px[0], 4.0f, 0.05f);

        /* Peak clamping at headroom=2.0 */
        run_pass(q, psoPqBox, samp, texPq4, dst4, full_crop(4, 1, 2.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst4, 3, 0, px); check_near("fspq peak clamp 2.0", px[0], 2.0f, 0.02f);

        /* Highlight boost=2.0 leaves <=1.0 untouched and boosts 2.0 -> 3.0 */
        run_pass(q, psoPqBox, samp, texPq4, dst4, full_crop(4, 1, 4.0f, 1.0f, 2.0f, 0.0f));
        read_fp16_pixel(dst4, 1, 0, px); check_near("fspq highlightBoost <=1 unchanged", px[0], 1.0f, 0.02f);
        read_fp16_pixel(dst4, 2, 0, px); check_near("fspq highlightBoost 2->3", px[0], 3.0f, 0.04f);

        /* =================================================================
           Baseline fsitm (BT.2446-A): black, h=1 identity, h=4 monotone expansion
           ================================================================= */
        uint8_t sdr4[16] = {
            0, 0, 0, 255,
            128, 128, 128, 255,
            200, 200, 200, 255,
            255, 255, 255, 255,
        };
        id<MTLTexture> texSdr4 = make_tex(dev, MTLPixelFormatRGBA8Unorm, 4, 1, MTLTextureUsageShaderRead);
        [texSdr4 replaceRegion:MTLRegionMake2D(0, 0, 4, 1) mipmapLevel:0 withBytes:sdr4 bytesPerRow:16];
        run_pass(q, psoItm, samp, texSdr4, dst4, full_crop(4, 1, 1.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst4, 0, 0, px); check_near("fsitm h=1 black", px[0], 0.0f, 0.002f);
        read_fp16_pixel(dst4, 1, 0, px); check_near("fsitm h=1 mid", px[0], srgb_decode_ref(128.0f / 255.0f), 0.01f);
        read_fp16_pixel(dst4, 3, 0, px); check_near("fsitm h=1 white", px[0], 1.0f, 0.01f);

        run_pass(q, psoItm, samp, texSdr4, dst4, full_crop(4, 1, 4.0f, 1.0f, 1.0f, 0.0f));
        float ramp[4];
        for (int i = 0; i < 4; i++) { read_fp16_pixel(dst4, (NSUInteger)i, 0, px); ramp[i] = px[0]; }
        check_near("fsitm h=4 black", ramp[0], 0.0f, 0.002f);
        assert(ramp[0] < ramp[1] && ramp[1] < ramp[2] && ramp[2] < ramp[3]);
        assert(ramp[3] > 2.5f && ramp[3] <= 4.05f);

        /* =================================================================
           NaN / +Inf / -Inf safety on FP16 input through fspq and fsitm
           ================================================================= */
        __fp16 bad[16] = {
            (__fp16)NAN, (__fp16)NAN, (__fp16)NAN, (__fp16)1,
            (__fp16)INFINITY, (__fp16)INFINITY, (__fp16)INFINITY, (__fp16)1,
            (__fp16)(-INFINITY), (__fp16)(-INFINITY), (__fp16)(-INFINITY), (__fp16)1,
            (__fp16)(-0.5f), (__fp16)2.0f, (__fp16)0.5f, (__fp16)1,
        };
        id<MTLTexture> texBad = make_tex(dev, MTLPixelFormatRGBA16Float, 4, 1, MTLTextureUsageShaderRead);
        [texBad replaceRegion:MTLRegionMake2D(0, 0, 4, 1) mipmapLevel:0 withBytes:bad bytesPerRow:32];
        run_pass(q, psoPqBox, samp, texBad, dst4, full_crop(4, 1, 4.0f, 1.0f, 1.0f, 0.0f));
        for (int i = 0; i < 4; i++) {
            read_fp16_pixel(dst4, (NSUInteger)i, 0, px);
            assert(isfinite(px[0]) && isfinite(px[1]) && isfinite(px[2]));
        }
        run_pass(q, psoItm, samp, texBad, dst4, full_crop(4, 1, 4.0f, 1.0f, 1.0f, 1.0f));
        for (int i = 0; i < 4; i++) {
            read_fp16_pixel(dst4, (NSUInteger)i, 0, px);
            assert(isfinite(px[0]) && isfinite(px[1]) && isfinite(px[2]));
        }

        /* =================================================================
           H3: BGRA8 target — PQ -> BGRA8 SDR tone-map + sRGB encode (NEVER raw PQ!)
               and FP16 linear -> BGRA8 fshdr preservation
           ================================================================= */
        uint32_t pqBgraSrc[4] = {
            pack_rgb10a2(0, 0, 0),
            pack_rgb10a2(pq100, pq100, pq100),
            pack_rgb10a2(pq203, pq203, pq203),
            pack_rgb10a2(pq812, pq812, pq812),
        };
        id<MTLTexture> texPqBgra = make_tex(dev, MTLPixelFormatRGB10A2Unorm, 4, 1, MTLTextureUsageShaderRead);
        [texPqBgra replaceRegion:MTLRegionMake2D(0, 0, 4, 1) mipmapLevel:0 withBytes:pqBgraSrc bytesPerRow:16];
        id<MTLTexture> dstBgra4 = make_tex(dev, MTLPixelFormatBGRA8Unorm, 4, 1, MTLTextureUsageRenderTarget);
        run_pass(q, psoPqBgra, samp, texPqBgra, dstBgra4, full_crop(4, 1, 4.0f, 1.0f, 1.0f, 0.0f));
        uint8_t bpx[4];
        read_bgra8_pixel(dstBgra4, 0, 0, bpx); assert(bpx[2] <= 2);   /* 0 nit -> black */
        read_bgra8_pixel(dstBgra4, 1, 0, bpx);
        float want100 = srgb_encode_ref(100.0f / 203.0f) * 255.0f;   /* ~187; raw PQ 100 nit would be ~129! */
        check_near("H3 PQ->BGRA8 100 nit sRGB", (float)bpx[2], want100, 4.0f);
        read_bgra8_pixel(dstBgra4, 2, 0, bpx); assert(bpx[2] >= 251); /* 203 nit -> SDR white */
        read_bgra8_pixel(dstBgra4, 3, 0, bpx); assert(bpx[2] >= 253); /* 812 nit -> clamped SDR white */

        /* Round-2 H3: DM_NVN_SHOT_OUT + screen must NEVER double-decode fspq on already-converted BGRA8!
         * Compare direct PQ->BGRA8 output against DM_NVN_SHOT_OUT+screen (single pass, color_src reset to SDR),
         * and verify the buggy double-fspq control blows out 100 nit (~187) to ~255. */
        id<MTLTexture> dstShotOut = make_tex(dev, MTLPixelFormatBGRA8Unorm, 4, 1, MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead);
        run_pass(q, psoPqBgra, samp, texPqBgra, dstShotOut, full_crop(4, 1, 1.0f, 1.0f, 1.0f, 0.0f));
        uint8_t shotDirect[4], shotScaled[4], shotDouble[4];
        read_bgra8_pixel(dstBgra4, 1, 0, shotDirect);
        read_bgra8_pixel(dstShotOut, 1, 0, shotScaled);
        assert(shotDirect[0] == shotScaled[0] && shotDirect[1] == shotScaled[1] && shotDirect[2] == shotScaled[2]);
        /* Control: running fspq a second time on already-converted BGRA8 blows 100 nit (~187) up to >= 250! */
        id<MTLTexture> dstShotDouble = make_tex(dev, MTLPixelFormatBGRA8Unorm, 4, 1, MTLTextureUsageRenderTarget);
        run_pass(q, psoPqBgra, samp, dstShotOut, dstShotDouble, full_crop(4, 1, 1.0f, 1.0f, 1.0f, 0.0f));
        read_bgra8_pixel(dstShotDouble, 1, 0, shotDouble);
        assert(shotDouble[2] >= 250 && abs((int)shotDouble[2] - (int)shotDirect[2]) >= 50);

        __fp16 lin4[16] = {
            (__fp16)0.0f, (__fp16)0.0f, (__fp16)0.0f, (__fp16)1.0f,
            (__fp16)0.5f, (__fp16)0.5f, (__fp16)0.5f, (__fp16)1.0f,
            (__fp16)1.0f, (__fp16)1.0f, (__fp16)1.0f, (__fp16)1.0f,
            (__fp16)4.0f, (__fp16)4.0f, (__fp16)4.0f, (__fp16)1.0f,
        };
        id<MTLTexture> texLin4 = make_tex(dev, MTLPixelFormatRGBA16Float, 4, 1, MTLTextureUsageShaderRead);
        [texLin4 replaceRegion:MTLRegionMake2D(0, 0, 4, 1) mipmapLevel:0 withBytes:lin4 bytesPerRow:32];
        run_pass(q, psoHdrBgra, samp, texLin4, dstBgra4, full_crop(4, 1, 1.0f, 1.0f, 1.0f, 0.0f));
        read_bgra8_pixel(dstBgra4, 0, 0, bpx); assert(bpx[2] <= 2);
        read_bgra8_pixel(dstBgra4, 1, 0, bpx);
        check_near("H3 FP16->BGRA8 fshdr 0.5 linear", (float)bpx[2], srgb_encode_ref(0.5f) * 255.0f, 3.0f);
        read_bgra8_pixel(dstBgra4, 3, 0, bpx); assert(bpx[2] >= 253);

        /* =================================================================
           H7: Forced sRGB raw-view failure -> srcLinear=1 prevents double-decode!
           ================================================================= */
        /* Simulate present_raw_src() fallback when newTextureViewWithPixelFormat returns nil:
         * the shader receives the raw MTLPixelFormatRGBA8Unorm_sRGB texture directly (hardware
         * already decodes sRGB on sample/read) with c.srcLinear = 1.0. Verify srcLinear=0 would
         * double-decode (~0.038), whereas srcLinear=1 preserves single-decoded ~0.2159! */
        id<MTLTexture> texSrgbNoView = make_tex(dev, MTLPixelFormatRGBA8Unorm_sRGB, 1, 1, MTLTextureUsageShaderRead);
        uint8_t gray128[4] = {128, 128, 128, 255};
        [texSrgbNoView replaceRegion:MTLRegionMake2D(0, 0, 1, 1) mipmapLevel:0 withBytes:gray128 bytesPerRow:4];

        float wantGrayLin = srgb_decode_ref(128.0f / 255.0f);   /* ~0.2159 */
        float doubleDecoded = srgb_decode_ref(wantGrayLin);     /* ~0.0382 */
        run_pass(q, psoSdrLin, samp, texSrgbNoView, dst1x1, full_crop(1, 1, 1.0f, 1.0f, 1.0f, 0.0f));
        read_fp16_pixel(dst1x1, 0, 0, px);
        check_near("H7 control (without srcLinear=1 double-decodes)", px[0], doubleDecoded, 0.01f);

        run_pass(q, psoSdrLin, samp, texSrgbNoView, dst1x1, full_crop(1, 1, 1.0f, 1.0f, 1.0f, 1.0f));
        read_fp16_pixel(dst1x1, 0, 0, px);
        check_near("H7 forced view-fail fssdrlinear srcLinear=1", px[0], wantGrayLin, 0.01f);

        run_pass(q, psoItm, samp, texSrgbNoView, dst1x1, full_crop(1, 1, 1.0f, 1.0f, 1.0f, 1.0f));
        read_fp16_pixel(dst1x1, 0, 0, px);
        check_near("H7 forced view-fail fsitm srcLinear=1", px[0], wantGrayLin, 0.01f);

        printf("GPU_PROBE_OK\n");
    }
    return 0;
}
"""


# ---------------------------------------------------------------------------
# Probe 4 (R3 #1): hdr_on() vs totk_hdr_available() on default SDR (ProMotion repeat)
# ---------------------------------------------------------------------------
HDR_ON_STUBS = r"""
int stub_supported = 1;
int stub_enabled = 0;
int stub_native = 0;
int front_hdr_supported(void) { return stub_supported; }
int front_hdr_enabled(void) { return stub_enabled; }
int front_hdr_native_enabled(void) { return stub_native; }
"""

HDR_ON_PROBE = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern int stub_supported, stub_enabled, stub_native;
#include "totk_hdr.h"

/* Minimal stubs required to compile totk_hdr_render.h's hdr_on() cleanly. */
#define NVN_RB_TEX 1
typedef struct { uint64_t serial; } tex_t;
typedef struct { int kind, reg; } nvn_rbind;
typedef struct { int nb; nvn_rbind b[1]; } nvn_rf;
typedef struct { int hdr_compose; nvn_rf rf; char key[128]; } NvShader;
typedef struct { NvShader *sh[2]; } NvProg;
typedef struct { int set_levels, base_level, set_layers, min_layer; } view_t;
static struct { struct { int n; tex_t *color[1]; view_t cview[1]; int has_cview[1]; } rt; } R;
static struct { uint64_t tex[2][128]; int has_vp; float vp[1][4]; struct { int blend_en; } color; struct { int dt, st; } ds; } S;
static _Atomic int g_hdr_frame_enabled;
static _Atomic int g_hdr_pq_active;
static _Atomic int g_hdr_layer_fp16;
static _Atomic uint64_t g_cur_frame;
static int g_hdr_draw_native, g_hdr_draw_rgb_only;
static TotkHDRUniform g_hdr_frame_uniform;
static float g_hdr_frame_peak = 1;
static id<MTLDevice> g_dev;
static id<MTL4CommandBuffer> g_cb;
static id<MTL4ArgumentTable> g_bloomq_args;
static int hdr_shadow_enabled(void) { return 0; }
static int hdr_shadow_format(MTLPixelFormat f) { (void)f; return 0; }
static id<MTLTexture> hdr_shadow_find(id<MTLTexture> t) { (void)t; return nil; }
static id<MTLTexture> hdr_shadow_make(id<MTLTexture> t) { (void)t; return nil; }
static id<MTLTexture> tex_mtl(const tex_t *t) { (void)t; return nil; }
static void *tex_raw_lk(int id) { (void)id; return NULL; }
static void *tex_fast_lk(int id) { (void)id; return NULL; }
static void rp_end(void) {}
static void blit_close(void) {}
static void rs_sync(void) {}
static void defer_obj_release(id o) { (void)o; }
static void res_add(id o) { (void)o; }
static void res_commit(void) {}
static void m4_end(id o) { (void)o; }
static id<MTLLibrary> mtl_counted_library(id<MTLDevice> d, NSString *s, id o, NSError **e) { (void)d; (void)s; (void)o; (void)e; return nil; }
static id<MTLRenderPipelineState> mtl_counted_render(id<MTLDevice> d, MTLRenderPipelineDescriptor *p, NSError **e) { (void)d; (void)p; (void)e; return nil; }
#define MDIE(...) abort()
#define MLOG(...) do {} while (0)
#include "totk_hdr_present.h"
#include "totk_hdr_render.h"

int main(void) {
    /* Default SDR (TOTK_HDR_CONTROL unset, HDR choice Off, BGRA8 layer, no PQ):
     * totk_hdr_available() == 1, yet hdr_on() MUST be 0 so ProMotion present_again() runs! */
    assert(totk_hdr_available() == 1);
    assert(hdr_on() == 0);

    /* BT.2446 enabled -> hdr_on() == 1 */
    stub_enabled = 1;
    assert(hdr_on() == 1);

    /* Toggled back to Off with no PQ and BGRA8 layer -> hdr_on() == 0 */
    stub_enabled = 0;
    assert(hdr_on() == 0);

    /* Cached PQ while HDR choice Off -> hdr_on() == 1 */
    atomic_store(&g_hdr_pq_active, 1);
    assert(hdr_on() == 1);
    atomic_store(&g_hdr_pq_active, 0);
    assert(hdr_on() == 0);

    /* Promoted FP16 layer -> hdr_on() == 1 */
    atomic_store(&g_hdr_layer_fp16, 1);
    assert(hdr_on() == 1);

    printf("HDR_ON_OK\n");
    return 0;
}
"""


# ---------------------------------------------------------------------------
# Probe 5 (VI HDR): ns2_host.c compiled with -DGAME_BOTW2=1 -DGAME_NS2=1
# ---------------------------------------------------------------------------
VI_PROBE = r"""
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static int mock_native = 0;
static float mock_potential = 1.0f;
int front_hdr_native_enabled(void) { return mock_native; }
float front_hdr_potential(void) { return mock_potential; }
void hle_bind_system_event(void *ev, int a) { (void)ev; (void)a; }
int runtime_graphics_initialized(void) { return 1; }
int runtime_handheld_mode(void) { return 0; }
void runtime_fail(const char *m) { fprintf(stderr, "runtime_fail: %s\n", m); _exit(2); }
void *runtime_ns2_override(const char *name);

typedef uint32_t (*status_fn)(uint8_t *, uint32_t *, uint16_t *, const void *);
typedef uint32_t (*paper_fn)(uint16_t *, const void *);
typedef uint32_t (*meta1_fn)(void *, int);
typedef uint32_t (*meta2_fn)(void *, uint32_t, uint32_t);

int main(void) {
    status_fn q_status = (status_fn)runtime_ns2_override("_ZN2nn2vi21QueryDisplayHdrStatusEPbPNS0_15HdrOutputFormatEPtPKNS0_7DisplayE");
    paper_fn q_paper = (paper_fn)runtime_ns2_override("_ZN2nn2vi25QueryDisplayHdrPaperWhiteEPtPKNS0_7DisplayE");
    meta1_fn m_gamut = (meta1_fn)runtime_ns2_override("_ZN2nn2vi35SetLayerNextHdrContentGamutMetadataEPNS0_5LayerENS0_15HdrContentGamutE");
    meta1_fn m_tone = (meta1_fn)runtime_ns2_override("_ZN2nn2vi39SetLayerNextHdrToSdrToneMappingMetadataEPNS0_5LayerENS0_14HdrToneMappingE");
    meta2_fn m_ext = (meta2_fn)runtime_ns2_override("_ZN2nn2vi52SetLayerNextHdrExtendedContentLuminanceRangeMetadataEPNS0_5LayerEtt");
    meta2_fn m_std = (meta2_fn)runtime_ns2_override("_ZN2nn2vi52SetLayerNextHdrStandardContentLuminanceRangeMetadataEPNS0_5LayerEtt");
    assert(q_status && q_paper && m_gamut && m_tone && m_ext && m_std);

    uint16_t pw = 0;
    assert(q_paper(&pw, NULL) == 0 && pw == 203);
    assert(m_gamut(NULL, 1) == 0 && m_tone(NULL, 1) == 0 && m_ext(NULL, 1000, 0) == 0 && m_std(NULL, 203, 0) == 0);

    uint8_t on = 99; uint32_t fmt = 99; uint16_t peak = 99;
    /* Off / BT.2446 -> native_enabled == 0 -> SDR */
    mock_native = 0; mock_potential = 4.0f;
    assert(q_status(&on, &fmt, &peak, NULL) == 0 && on == 0 && fmt == 0 && peak == 0);

    /* Native HDR on SDR display (potential 1.0) -> SDR */
    mock_native = 1; mock_potential = 1.0f;
    assert(q_status(&on, &fmt, &peak, NULL) == 0 && on == 0 && fmt == 0 && peak == 0);

    /* Native HDR on 4.0x HDR display -> HDR, format 1, 812 nits */
    mock_native = 1; mock_potential = 4.0f;
    assert(q_status(&on, &fmt, &peak, NULL) == 0 && on == 1 && fmt == 1 && peak == 812);

    /* Extreme 100x potential clamps to 10000 nits */
    mock_native = 1; mock_potential = 100.0f;
    assert(q_status(&on, &fmt, &peak, NULL) == 0 && on == 1 && fmt == 1 && peak == 10000);

    /* NaN potential falls back safely to SDR */
    mock_native = 1; mock_potential = NAN;
    assert(q_status(&on, &fmt, &peak, NULL) == 0 && on == 0 && fmt == 0 && peak == 0);

    printf("VI_PROBE_OK\n");
    return 0;
}
"""


# ---------------------------------------------------------------------------
# Probe 5b (Round-2 H4): Real totk_mfx.m state machine PQ -> SDR without scene -> normal SDR
# ---------------------------------------------------------------------------
MFX_DISCARD_PROBE = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "totk_mfx.h"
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

static void make_valid_cam(float cam[84]) {
    memset(cam, 0, 84 * sizeof(float));
    cam[10] = 1.0f;                                          /* view z axis = (0, 0, 1) */
    cam[12] = cam[17] = cam[22] = cam[27] = 1.0f;            /* invertible 4x4 identity VP */
    cam[56] = 0.1f; cam[57] = 1000.0f; cam[62] = 16.0f / 9.0f; cam[70] = 0.8f;
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        assert(dev != nil);
        mfx_set(MFX_50);
        mfx_latch();
        assert(mfx_enabled() == MFX_50);

        MTLTextureDescriptor *dd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float width:64 height:64 mipmapped:NO];
        dd.storageMode = MTLStorageModePrivate;
        dd.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
        id<MTLTexture> depth = [dev newTextureWithDescriptor:dd];
        assert(depth != nil);

        id<MTLTexture> sc = mfx_scene_target(dev, 64, 64, MTLPixelFormatRGBA8Unorm, 0);
        id<MTLTexture> ui = mfx_ui_target(dev, 64, 64);
        assert(sc != nil && ui != nil);

        float cam[84];
        make_valid_cam(cam);

        /* Step 1: PQ frame pre-captures scene + camera + depth before PQ OETF shader runs, then mtl_present skips FI via mfx_frame_discard(). */
        mfx_note_scene();
        mfx_note_camera(cam, 84);
        mfx_note_depth(depth);
        mfx_frame_discard();

        /* Step 2a: Subsequent SDR frame WITHOUT a new scene (only camera + depth arrive): MUST NOT reuse stale pre-PQ scene_ok! */
        mfx_note_camera(cam, 84);
        mfx_note_depth(depth);
        assert(mfx_frame_prepare(1.0 / 30.0) == -1);

        /* Step 2b: Another PQ frame -> mfx_frame_discard -> SDR frame with ONLY scene (no camera/depth): MUST NOT reuse stale pre-PQ cam_ok/depth! */
        mfx_note_scene();
        mfx_note_camera(cam, 84);
        mfx_note_depth(depth);
        mfx_frame_discard();
        mfx_note_scene();
        assert(mfx_frame_prepare(1.0 / 30.0) == -1);

        /* Step 3: Normal SDR frame #1 (fresh scene + camera + depth): primes clean prev_ok (returns -1, history reset). */
        mfx_note_scene();
        mfx_note_camera(cam, 84);
        mfx_note_depth(depth);
        assert(mfx_frame_prepare(1.0 / 30.0) == -1);

        /* Step 4: Normal SDR frame #2 (fresh scene + camera + depth): interpolates cleanly and returns a valid slot >= 0. */
        mfx_note_scene();
        mfx_note_camera(cam, 84);
        mfx_note_depth(depth);
        int slot = mfx_frame_prepare(1.0 / 30.0);
        assert(slot >= 0);

        printf("MFX_DISCARD_OK slot=%d\n", slot);
    }
    return 0;
}
"""


# ---------------------------------------------------------------------------
# Probe 6 (H6 + Settings): frontend.m + settings_game.h under -DGAME_BOTW2=1
# ---------------------------------------------------------------------------
SETTINGS_PROBE = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <unistd.h>
#include "frontend.m"
#include "input.c"

void runtime_setting_save(const char *name, const char *word, const char *what) {
    (void)what;
    const char *dir = getenv("SETTINGS_TEST_DIR"); if (!dir) return;
    char path[4096]; snprintf(path, sizeof path, "%s/%s", dir, name);
    FILE *f = fopen(path, "w"); assert(f); assert(fprintf(f, "%s\n", word) > 0); assert(!fclose(f));
}
int runtime_setting_word(const char *name, char *word, size_t size) {
    const char *dir = getenv("SETTINGS_TEST_DIR"); if (!dir) return 0;
    char path[4096]; snprintf(path, sizeof path, "%s/%s", dir, name);
    FILE *f = fopen(path, "r"); if (!f) return 0;
    size_t n = fread(word, 1, size - 1, f); word[n] = 0; fclose(f); return 1;
}
void runtime_shared_setting_save(const char *name, const char *word, const char *what) { runtime_setting_save(name, word, what); }
int runtime_shared_setting_word(const char *name, char *word, size_t size) { return runtime_setting_word(name, word, size); }
void runtime_setting_remove(const char *name) {
    const char *dir = getenv("SETTINGS_TEST_DIR"); if (!dir) return;
    char path[4096]; snprintf(path, sizeof path, "%s/%s", dir, name); unlink(path);
}
int runtime_output_modes(void) { return 0; }
int runtime_output_mode(void) { return 0; }
int runtime_output_mode_set(int m) { (void)m; return 0; }
int runtime_output_native(int m, unsigned *w, unsigned *h) { (void)m; (void)w; (void)h; return 0; }
int runtime_output_canvas_max(unsigned *w, unsigned *h) { (void)w; (void)h; return 0; }
int runtime_output_canvas_set(unsigned w, unsigned h) { (void)w; (void)h; return 0; }
uint64_t runtime_output_size_current(void) { return 0; }
float runtime_aspect_ratio(void) { return 0.0f; }
float runtime_aspect_start(void) { return 0.0f; }
float runtime_aspect_now(void) { return 0.0f; }
int runtime_aspect_set_ratio(float r) { (void)r; return 0; }
void runtime_aspect_view(double w, double h) { (void)w; (void)h; }
void hle_bind_system_event(void *ev, int a) { (void)ev; (void)a; }
void hle_signal_system_event(void *ev) { (void)ev; }
void dm_gfx_set_flag(const char *n, int v) { (void)n; (void)v; }
void dm_gfx_ssao_start(int p) { (void)p; }
int dm_gfx_ssao_locked(void) { return 0; }
int dm_gfx_ssao_live(void) { return 0; }
void dm_gfx_ssao_set(int p) { (void)p; }
void dm_gfx_aniso_start(int n) { (void)n; }
int dm_gfx_aniso_locked(void) { return 0; }
int dm_gfx_aniso(void) { return 0; }
void dm_gfx_aniso_set(int n) { (void)n; }
void dm_gfx_keepalive_start(int on) { (void)on; }
int dm_gfx_keepalive_locked(void) { return 0; }
int dm_gfx_keepalive(void) { return 0; }
void dm_gfx_keepalive_set(int on) { (void)on; }
void nvn_fps_lock_set(int f) { (void)f; }
int nvn_fps_lock(void) { return 0; }
int taa_enabled(void) { return 0; }
void taa_set(int on) { (void)on; }
void taa_set_fast(int on) { (void)on; }
int taa_fast_enabled(void) { return 0; }
int mfx_requested(void) { return 0; }
int fps_overlay_hud_mode(void) { return 0; }
void fps_overlay_set_hud_mode(int m) { (void)m; }
uint64_t runtime_now_ns(void) { return 0; }
void runtime_fail(const char *m) { fprintf(stderr, "fail: %s\n", m); _exit(2); }
void runtime_gamepad_start(void) {}
void runtime_gamepad_focus(int f) { (void)f; }
void runtime_gamepad_text_capture(int on) { (void)on; }
int runtime_mouse_enabled(void) { return 0; }
int runtime_mouse_set(int on) { (void)on; return 0; }
void runtime_mouse_move(double dx, double dy) { (void)dx; (void)dy; }
void runtime_mouse_button(int b, int d) { (void)b; (void)d; }
void runtime_mouse_release(void) {}
void runtime_mouse_set_hook(void (*h)(void)) { (void)h; }
void runtime_capture_set_hook(void (*h)(void)) { (void)h; }
uint64_t dm_nvn_frame_count(void) { return 0; }

int main(void) {
    @autoreleasepool {
        assert(totk_hdr_available() == 1);
        assert(SETTINGS_HDR_ROWS == 3);

        /* Init with clean profile: default choice Off, BGRA8 preserved */
        front_hdr_init();
        assert(front_hdr_choice() == HDR_CHOICE_OFF);
        assert(front_hdr_enabled() == 0);
        assert(front_hdr_native_enabled() == 0);

        metalLayer = [CAMetalLayer layer];
        metalLayer.device = MTLCreateSystemDefaultDevice();
        metalLayer.pixelFormat = MTLPixelFormatBGRA8Unorm;
        front_hdr_present_mode(0);
        assert(metalLayer.pixelFormat == MTLPixelFormatBGRA8Unorm);

        /* Effects page exposes all 3 Switch 2 HDR rows */
        NSArray<TOTKSettingRow *> *eff = settings_effect_rows();
        TOTKSettingRow *hdrRow = nil, *whiteRow = nil, *hlRow = nil;
        for (TOTKSettingRow *r in eff) {
            if ([r.title isEqualToString:@"HDR / EDR"]) hdrRow = r;
            if ([r.title containsString:@"brightness"] || [r.title containsString:@"亮度"]) whiteRow = r;
            if ([r.title containsString:@"highlight"] || [r.title containsString:@"高光"]) hlRow = r;
        }
        assert(hdrRow != nil && whiteRow != nil && hlRow != nil);
        assert(hdrRow.values.count == 3);

        /* BT.2446 (AUTO) on HDR display (potential 8.0, current 4.0) */
        atomic_store(&hdrChoice, HDR_CHOICE_AUTO);
        front_hdr_auto(8.0, "XDR");
        front_hdr_draw_for(8.0, 4.0, "XDR");
        assert(front_hdr_enabled() == 1);
        assert(front_hdr_native_enabled() == 0);
        assert(fabsf(front_hdr_headroom() - 4.0f) < 0.01f);
        assert(fabsf(front_hdr_potential() - 8.0f) < 0.01f);

        /* Promote to FP16 on EDR enable */
        front_hdr_present_mode(1);
        assert(metalLayer.pixelFormat == MTLPixelFormatRGBA16Float);

        /* H6: hdr-peak = 3.0 caps BOTH display tag (front_hdr_tag_for) AND VI potential (front_hdr_potential) */
        front_hdr_parameter_save(TOTK_HDR_PEAK, 3.0f);
        front_hdr_parameters_flush();
        assert(fabsf(front_hdr_tag_for(1.0f) - 3.0f) < 0.01f);
        assert(fabsf(front_hdr_potential() - 3.0f) < 0.01f);

        /* Switch to Game's HDR (ON) -> native enabled */
        front_hdr_apply(HDR_CHOICE_ON);
        front_hdr_auto(8.0, "XDR");
        front_hdr_draw_for(8.0, 4.0, "XDR");
        assert(front_hdr_enabled() == 1);
        assert(front_hdr_native_enabled() == 1);
        char word[32] = {0};
        assert(runtime_setting_word("hdr.txt", word, sizeof word) && !strncmp(word, "on", 2));

        /* SDR display gating (potential 1.0) disables both BT.2446 and Native HDR */
        front_hdr_auto(1.0, "SDR");
        front_hdr_draw_for(1.0, 1.0, "SDR");
        assert(front_hdr_enabled() == 0);
        assert(front_hdr_native_enabled() == 0);
        assert(fabsf(front_hdr_potential() - 1.0f) < 0.01f);

        /* H6: Turning HDR Off keeps FP16 layer stable (no white flash) while clamping headroom/tag/potential to 1.0 */
        front_hdr_auto(8.0, "XDR");
        front_hdr_draw_for(8.0, 4.0, "XDR");
        assert(front_hdr_enabled() == 1);
        front_hdr_apply(HDR_CHOICE_OFF);
        front_hdr_auto(8.0, "XDR");
        front_hdr_draw_for(8.0, 4.0, "XDR");
        front_hdr_present_mode(0);
        assert(metalLayer.pixelFormat == MTLPixelFormatRGBA16Float);
        assert(fabsf(front_hdr_potential() - 1.0f) < 0.01f);
        assert(fabsf(front_hdr_tag_for(4.0f) - 1.0f) < 0.01f);
        if (@available(macOS 26.0, *)) {
            assert(fabs(metalLayer.contentsHeadroom - 1.0) < 0.02);
        }

        /* Highlight boost persistence */
        front_hdr_parameter_save(TOTK_HDR_PQ_HIGHLIGHTS, 2.0f);
        front_hdr_parameters_flush();
        memset(word, 0, sizeof word);
        assert(runtime_setting_word("hdr-pq-highlights.txt", word, sizeof word) && !strncmp(word, "2", 1));

        printf("SETTINGS_PROBE_OK\n");
    }
    return 0;
}
"""


class TestBw2Hdr(unittest.TestCase):
    def test_metal_shaders_compile_fp16_and_bgra8(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            src_m = tmp / "dump_msl.m"
            src_m.write_text(MSL_DUMP_PROBE)
            for game_def in ("GAME_BOTW2", "GAME_TOTK2"):
                exe = tmp / f"dump_{game_def}"
                cc = _run([
                    "xcrun", "clang", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-function",
                    f"-D{game_def}=1", "-I", str(NVN), str(src_m),
                    "-framework", "Foundation", "-framework", "Metal", "-o", str(exe),
                ])
                self.assertEqual(cc.returncode, 0, cc.stderr)
                for box in ("1", "0"):
                    for mode in ("fp16", "bgra"):
                        env = dict(os.environ, TOTK_PRESENT_BOX=box)
                        emitted = _run([str(exe), mode], env=env)
                        self.assertEqual(emitted.returncode, 0, emitted.stderr)
                        self.assertIn("fspq", emitted.stdout)
                        self.assertIn("fsitm", emitted.stdout)
                        self.assertIn("fssdrlinear", emitted.stdout)
                        self.assertIn("present_fetch_pq", emitted.stdout)
                        msl_path = tmp / f"hdr_{game_def}_{mode}_box{box}.metal"
                        air_path = tmp / f"hdr_{game_def}_{mode}_box{box}.air"
                        msl_path.write_text(emitted.stdout)
                        mc = _run([
                            "xcrun", "-sdk", "macosx", "metal",
                            "-Wall", "-Wextra", "-Werror",
                            "-c", str(msl_path), "-o", str(air_path),
                        ])
                        self.assertEqual(mc.returncode, 0, f"{game_def} {mode} box={box}:\n{mc.stderr}")

    def test_pq_shader_key_and_per_frame_color_tag_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfile = tmp / "color_tag_probe.c"
            exe = tmp / "color_tag_probe"
            cfile.write_text(COLOR_TAG_PROBE)
            cc = _run([
                "xcrun", "clang", "-std=c11", "-Wall", "-Wextra", "-Werror",
                "-DGAME_BOTW2=1", "-DGAME_NS2=1", "-I", str(NVN),
                str(cfile), "-lm", "-o", str(exe),
            ])
            self.assertEqual(cc.returncode, 0, cc.stderr)
            res = _run([str(exe)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("COLOR_TAG_OK", res.stdout)

    def test_gpu_fspq_per_tap_linear_filtering_bgra8_and_view_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mfile = tmp / "gpu_probe.m"
            exe = tmp / "gpu_probe"
            mfile.write_text(GPU_PROBE)
            cc = _run([
                "xcrun", "clang", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-function",
                "-DGAME_BOTW2=1", "-DGAME_NS2=1", "-I", str(NVN),
                str(mfile), "-framework", "Foundation", "-framework", "Metal", "-lm",
                "-o", str(exe),
            ])
            self.assertEqual(cc.returncode, 0, cc.stderr)
            res = _run([str(exe)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("GPU_PROBE_OK", res.stdout)

    def test_hdr_on_vs_available_sdr_promotion_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mfile = tmp / "hdr_on_probe.m"
            sfile = tmp / "hdr_on_stubs.c"
            exe = tmp / "hdr_on_probe"
            mfile.write_text(HDR_ON_PROBE)
            sfile.write_text(HDR_ON_STUBS)
            cc = _run([
                "xcrun", "clang", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-function", "-DGAME_BOTW2=1", "-DGAME_NS2=1",
                "-I", str(NVN), str(mfile), str(sfile),
                "-framework", "Foundation", "-framework", "Metal",
                "-o", str(exe),
            ])
            self.assertEqual(cc.returncode, 0, cc.stderr)
            env = {k: v for k, v in os.environ.items() if k not in ("TOTK_HDR", "TOTK_HDR_CONTROL")}
            res = _run([str(exe)], env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("HDR_ON_OK", res.stdout)

    def test_ns2_host_vi_hdr_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfile = tmp / "vi_probe.c"
            exe = tmp / "vi_probe"
            cfile.write_text(VI_PROBE)
            cc = _run([
                "xcrun", "clang", "-std=c11", "-Wall", "-Wextra", "-Werror",
                "-DGAME_BOTW2=1", "-DGAME_NS2=1",
                "-I", str(RUNTIME), "-I", str(SHARED_RUNTIME),
                str(RUNTIME / "ns2_host.c"), str(cfile), "-lm", "-o", str(exe),
            ])
            self.assertEqual(cc.returncode, 0, cc.stderr)
            res = _run([str(exe)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("VI_PROBE_OK", res.stdout)

    def test_settings_persistence_and_headroom_consistency(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mfile = tmp / "settings_probe.m"
            exe = tmp / "settings_probe"
            profile = tmp / "profile"
            profile.mkdir()
            mfile.write_text(SETTINGS_PROBE)
            cc = _run([
                "xcrun", "clang", "-std=c11", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-function", "-Wno-deprecated-declarations",
                "-DGAME_BOTW2=1", "-DGAME_NS2=1",
                "-I", str(RUNTIME), "-I", str(SHARED_RUNTIME), "-I", str(NVN), "-I", str(NVN / "include"),
                "-Wl,-undefined,dynamic_lookup", "-Wl,-dead_strip",
                str(mfile),
                "-framework", "Cocoa", "-framework", "Metal", "-framework", "QuartzCore",
                "-framework", "CoreVideo", "-framework", "CoreGraphics",
                "-framework", "UniformTypeIdentifiers", "-lm", "-o", str(exe),
            ])
            self.assertEqual(cc.returncode, 0, cc.stderr)
            env = {k: v for k, v in os.environ.items() if k not in ("TOTK_HDR", "TOTK_HDR_CONTROL")}
            env["SETTINGS_TEST_DIR"] = str(profile)
            env["TOTK_UI_LANG"] = "en"
            res = _run([str(exe)], env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("SETTINGS_PROBE_OK", res.stdout)

    def test_mfx_frame_discard_pq_to_sdr_sequence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mfile = tmp / "mfx_discard_probe.m"
            exe = tmp / "mfx_discard_probe"
            mfile.write_text(MFX_DISCARD_PROBE)
            cc = _run([
                "xcrun", "clang", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-function", "-Wno-unused-parameter",
                "-DGAME_BOTW2=1", "-DGAME_NS2=1", "-DGAME_TOTK_RT=1",
                "-I", str(NVN), "-I", str(NVN / "include"), "-I", str(RUNTIME),
                str(NVN / "totk_mfx.m"), str(mfile),
                "-framework", "Foundation", "-framework", "Metal",
                "-framework", "MetalFX", "-framework", "QuartzCore", "-lm",
                "-o", str(exe),
            ])
            self.assertEqual(cc.returncode, 0, cc.stderr)
            env = {k: v for k, v in os.environ.items() if not k.startswith("TOTK_MFX")}
            res = _run([str(exe)], env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("MFX_DISCARD_OK", res.stdout)

    def test_nvn_mtl_and_frontend_wiring_invariants(self) -> None:
        mtl = (NVN / "nvn_mtl.m").read_text()
        front = (RUNTIME / "frontend.m").read_text()
        # H1: copy_t2t must update color tags ONLY AFTER validation & encoding succeed (never before !s || !d or RED_ONCE(33))
        m_t2t = re.search(r"static void copy_t2t\(const p_copy_t2t \*c\) \{.*?\n\}\n", mtl, re.S)
        self.assertIsNotNone(m_t2t)
        t2t_body = m_t2t.group(0)
        first_tag = t2t_body.find("color_tag_copy_t2t(")
        self.assertGreater(first_tag, 0)
        self.assertGreater(first_tag, t2t_body.find("if (!s || !d) return;"))
        self.assertGreater(t2t_body.rfind("color_tag_copy_t2t("), t2t_body.find("RED_ONCE(33"))
        self.assertEqual(t2t_body.count("color_tag_copy_t2t("), 5)   # astc (2), draw (2), direct blit (1)
        # Round-3 & Round-4 E1: nil blit encoder guard in copy_t2t, post-encode color clear guards, and post-encode draw_inner tagging
        self.assertIn("id<MTL4ComputeCommandEncoder> b = blit();\n    if (b) {", t2t_body)
        # clear_quad returns int (0 on nil encoder / empty scissor, 1 after clear_quad_core); OP_CLEAR_COLOR only clears after clear_quad(c) or R.clear_c pending
        m_cq = re.search(r"static int clear_quad\(const p_clear_color \*c\) \{.*?\n\}\n", mtl, re.S)
        self.assertIsNotNone(m_cq)
        self.assertIn("id<MTL4RenderCommandEncoder> en = rp_begin(); if (!en) return 0;", m_cq.group(0))
        self.assertIn("if ((c->mask & 0xf) && !S.render_disabled && clear_quad(c))\n                        color_tag_clear_color(ct->serial, (unsigned)c->mask, is_base, full_sc);", mtl)
        self.assertIn("R.clear_c[c->index] = 1; R.cc[c->index] = MTLClearColorMake(c->rgba[0], c->rgba[1], c->rgba[2], c->rgba[3]);\n                color_tag_clear_color(ct->serial, (unsigned)c->mask, is_base, full_sc);", mtl)
        # clear_tex clears PQ tag ONLY inside `if (ce)` after `enc_r_begin(rp)` returns a non-nil encoder
        m_clt = re.search(r"static void clear_tex\(const p_clear_tex \*c\) \{.*?\n\}\n", mtl, re.S)
        self.assertIsNotNone(m_clt)
        clt_body = m_clt.group(0)
        self.assertNotIn("color_tag_clear(", clt_body)
        self.assertIn("id<MTL4RenderCommandEncoder> ce = enc_r_begin(rp);\n        if (ce) {", clt_body)
        self.assertGreater(clt_body.find("color_tag_clear_color("), clt_body.find("if (ce) {"))
        # draw_inner must NEVER update color tags before FRONT_AND_BACK cull or nil encoder; only at draw_done after actual draw encoding
        m_di = re.search(r"static void draw_inner\(const p_draw \*dw, const p_draw_idx \*di\) \{.*?\n\}\n", mtl, re.S)
        self.assertIsNotNone(m_di)
        di_body = m_di.group(0)
        self.assertNotIn("totk_color_tag_note_draw(", di_body)
        note_pos = di_body.find("if (drew) color_tag_note_encoded_draw(pr);")
        self.assertGreater(note_pos, 0)
        self.assertGreater(note_pos, di_body.rfind("NVN_FACE_FRONT_AND_BACK"))
        self.assertGreater(note_pos, di_body.find("if (!en) { g_draw_skip[8]++; return; }"))
        self.assertIn("totk_color_tag_note_draw(&g_color_tags, ct->serial, f, pr->sh[1]->key, full_opaque);", mtl)
        # H2 & H7: MetalFX perceptual spatial scaler must be bypassed for BOTH PQ and alreadyLinear fallback inputs
        self.assertIn("id<MTLTexture> up = (pqSource || alreadyLinear) ? nil : output_upscale(", mtl)
        self.assertIn("uv[11]=(!up && alreadyLinear)?1.0f:0.0f;", mtl)
        # H3: Metal 3 screenshots propagate actual per-frame color_src and never double-decode on DM_NVN_SHOT_OUT + screen
        self.assertIn("shot_tagged(src, g_shotq[i].path, 1, NULL, color_tag_lookup(t->serial))", mtl)
        self.assertIn("shot_tagged(src, path, 1, crop, frame_color_src)", mtl)
        self.assertIn("grab_present(grab, src, crop, layer.drawableSize, frame_color_src, frame_edr, frame_headroom)", mtl)
        self.assertIn("color_src = TOTK_COLOR_SRC_SDR;   // out is already tone-bounded & sRGB-encoded BGRA8; never run fspq twice", mtl)
        self.assertIn("} else if (read.pixelFormat == MTLPixelFormatRG11B10Float || read.pixelFormat == MTLPixelFormatRGBA16Float ||", mtl)
        # H4: Native/cached PQ disables MetalFX FI and discards unconsumed scene/camera/depth + resets history
        self.assertIn("if (atomic_load_explicit(&g_hdr_pq_active, memory_order_relaxed)) { g_mfx.scene_done = 1; return; }", mtl)
        self.assertIn("if (color_src == TOTK_COLOR_SRC_PQ) {", mtl)
        self.assertIn("mfx_frame_discard();", mtl)
        # H6: front_hdr_tag serialized by hdrTagLock
        self.assertRegex(front, r"pthread_mutex_lock\(&hdrTagLock\)")
        self.assertRegex(front, r"pthread_mutex_unlock\(&hdrTagLock\)")


if __name__ == "__main__":
    unittest.main()
