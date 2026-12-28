/* Scene-referred Mac HDR, ported from the RenoDX rendering approach. Apple EDR
 * is relative to the current system SDR white; it is not Windows' 80-nit scRGB.
 * This is a new tone map of the game's lighting, not an HDR-authored game master. */
#pragma once
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <stdatomic.h>
#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif
/* The games whose Mac build has the HDR engine: TOTK (1.4.3 checks it at run time, totk_hdr_available) and Breath of
 * the Wild 1.9.0 (its compose f7ee6fe1, botw_hdr_compose_source). BotW 1.6.0 has none. */
#if defined(__APPLE__) && TARGET_OS_OSX && (!defined(GAME_BOTW) || defined(GAME_BOTW190))
#define TOTK_HDR_MAC 1
#endif
static inline int totk_hdr_requested(void) {
#if defined(TOTK_HDR_MAC)
    static _Atomic int cached = -1;
    int v = atomic_load(&cached);
    if (v < 0) { const char *e = getenv("TOTK_HDR"); v = e && !strcmp(e,"1"); atomic_store(&cached,v); }
    return v;
#else
    return 0;
#endif
}
/* The Mac frontends for TOTK 1.4.3, its Switch 2 Edition, and BotW 1.9.0 expose HDR presentation. Compose-shader twins
 * still require their own verified key and source layout. Shared graphics objects must ask: they serve other versions too. */
#if defined(TOTK_HDR_MAC) && !defined(TOTK_HDR_FRONTEND)
extern int front_hdr_supported(void) __attribute__((weak_import));
extern int front_hdr_enabled(void) __attribute__((weak_import));
#if defined(GAME_TOTK2) || defined(GAME_BOTW2)
extern int front_hdr_native_enabled(void) __attribute__((weak_import));
#endif
#endif
static inline int totk_hdr_available(void) {
#if defined(TOTK_HDR_MAC)
#ifdef TOTK_HDR_FRONTEND
#if defined(TOTK_GAME_V143) || defined(GAME_TOTK2) || defined(GAME_BOTW2) || defined(GAME_BOTW190)
    static _Atomic int cached=-1;int v=atomic_load(&cached);
    if(v<0){const char *e=getenv("TOTK_HDR_CONTROL");v=!(e && !strcmp(e,"0"));atomic_store(&cached,v);}return v;
#else
    return 0;
#endif
#else
    return front_hdr_supported && front_hdr_supported();
#endif
#else
    return 0;
#endif
}
#ifndef TOTK_HDR_FRONTEND
static inline int totk_hdr_active(void) {
#if defined(TOTK_HDR_MAC)
#if defined(GAME_TOTK2) || defined(GAME_BOTW2)
    return totk_hdr_available() && front_hdr_native_enabled && front_hdr_native_enabled();
#else
    return totk_hdr_available() && front_hdr_enabled && front_hdr_enabled();
#endif
#else
    return 0;
#endif
}
#endif
/* Parameters follow RenoDX's scene/graphics whites and grading separation.
 * Apple EDR uses relative SDR-white units; peak 0 selects the current display.
 * Keep the host and Metal uniform layout at four groups of four floats. */
enum {
    TOTK_HDR_PEAK, TOTK_HDR_GAME_WHITE, TOTK_HDR_UI_WHITE, TOTK_HDR_EXPOSURE,
    TOTK_HDR_HIGHLIGHTS, TOTK_HDR_SHADOWS, TOTK_HDR_CONTRAST, TOTK_HDR_SATURATION,
    TOTK_HDR_BLOOM, TOTK_HDR_SDR_PIVOT, TOTK_HDR_HUE, TOTK_HDR_PURITY,
    TOTK_HDR_VANILLA_SATURATION, TOTK_HDR_PQ_HIGHLIGHTS, TOTK_HDR_PARAMETER_COUNT
};
typedef struct { const char *file; float minimum, maximum, initial; } TotkHDRParameter;
static const TotkHDRParameter totk_hdr_parameters[TOTK_HDR_PARAMETER_COUNT]={
    {"hdr-peak.txt",0,16,0}, {"hdr-game-white.txt",0.25f,4,1}, {"hdr-ui-white.txt",0.25f,4,1},
    {"hdr-exposure.txt",-3,3,0}, {"hdr-highlights.txt",0.25f,2,1}, {"hdr-shadows.txt",0.25f,2,1},
    {"hdr-contrast.txt",0.5f,1.5f,1}, {"hdr-saturation.txt",0,2,1}, {"hdr-bloom.txt",0,2,1},
    {"hdr-sdr-pivot.txt",0,0.6f,0.18f}, {"hdr-hue.txt",0,1,0.7f}, {"hdr-purity.txt",0,1,0.65f},
    {"hdr-vanilla-saturation.txt",0,1,1}, {"hdr-pq-highlights.txt",0.5f,4,1}
};
typedef struct { float v[16]; } TotkHDRUniform;
#if defined(TOTK_HDR_MAC) && !defined(TOTK_HDR_FRONTEND)
extern void front_hdr_parameters(float *values) __attribute__((weak_import));
#endif
/* Cap a display headroom reading by hdr-peak.txt (when > 0), keeping >= 1.0. */
static inline float totk_hdr_cap_headroom(float headroom) {
    float h = isfinite(headroom) ? fmaxf(headroom, 1.0f) : 1.0f;
#if defined(TOTK_HDR_MAC) && !defined(TOTK_HDR_FRONTEND)
    float p[TOTK_HDR_PARAMETER_COUNT];
    for (int i = 0; i < TOTK_HDR_PARAMETER_COUNT; i++) p[i] = totk_hdr_parameters[i].initial;
    if (front_hdr_parameters) front_hdr_parameters(p);
    if (p[TOTK_HDR_PEAK] > 0.0f) h = fminf(h, fmaxf(p[TOTK_HDR_PEAK], 1.0f));
#endif
    return h;
}
/* Explicit per-target / per-frame color transfer tags (used by present, screenshots, and MetalFX FI).
 * SDR: standard gamma/sRGB target (8-bit or 10-bit SDR).
 * PQ: Switch 2 ST.2084 PQ BT.2020 target, tagged only when a verified PQ OETF shader wrote it.
 * LINEAR_FP16: scene-referred extended-linear sRGB FP16 (Switch 1 RenoDX companion / MetalFX HDR). */
enum {
    TOTK_COLOR_SRC_SDR = 0,
    TOTK_COLOR_SRC_PQ = 1,
    TOTK_COLOR_SRC_LINEAR_FP16 = 2,
};
static inline int totk_hdr_key_eq64(const char *key, const char *hex64) {
    return key && !strncmp(key, hex64, 64) && (key[64] == '\0' || key[64] == '-');
}
/* Verified Switch 2 ST.2084 PQ BT.2020 output fragment shaders. */
static inline int totk_hdr_is_pq_shader_key(const char *key) {
#ifdef GAME_TOTK2
    return totk_hdr_key_eq64(key, "28e0e425f369e5e6ae96ee6bfec5d32eafb462dcfdfcdd705e069bba0133c5e5") ||
           totk_hdr_key_eq64(key, "2a5318b2e6a1aee29ace4d49e0aa818e9e12696303d199f7252cdc04bab680e5");
#elif defined(GAME_BOTW2)
    /* BotW NS2: standard fullscreen PQ (a360b1dc) + VR lens-distortion PQ variants (1baae46b, e1a6d737). */
    return totk_hdr_key_eq64(key, "a360b1dc79bd3a9eccc401f26075576073c7c4f88982676092968eb048dfca34") ||
           totk_hdr_key_eq64(key, "1baae46b68bbc632539b38d01518bd13669f5dc23946844c9167d1f64d4b7c2c") ||
           totk_hdr_key_eq64(key, "e1a6d73762b9897aa32987dceff63d4ce1a7e6ffc5fe61ab9dd96582836df9a9");
#else
    (void)key; return 0;
#endif
}
/* Verified Switch 2 fullscreen SDR replacement/compose fragment shaders (allowed to clear same-frame PQ when drawn
 * with full-surface opaque state; arbitrary non-PQ draws never guess fullscreen coverage from vertex count). */
static inline int totk_hdr_is_sdr_replace_shader_key(const char *key) {
#ifdef GAME_BOTW2
    /* BotW NS2 verified fullscreen SDR compose shader (8df2e4b9). */
    return totk_hdr_key_eq64(key, "8df2e4b9effddb1f1a874a09914c37bac8e348df06315925efb3cecc1bddd15c");
#else
    (void)key; return 0;
#endif
}
enum { TOTK_COLOR_TAG_SLOTS = 32 };
typedef struct { uint64_t serial, frame, used; int tag; } TotkColorTagEntry;
typedef struct {
    TotkColorTagEntry e[TOTK_COLOR_TAG_SLOTS];
    uint64_t clock, last_pq_frame;
    int has_pq;
} TotkColorTagTable;
static inline void totk_color_tag_set(TotkColorTagTable *tb, uint64_t serial, uint64_t frame, int tag) {
    if (!tb || !serial) return;
    int slot = -1; uint64_t oldest = UINT64_MAX;
    for (int i = 0; i < TOTK_COLOR_TAG_SLOTS; i++) {
        if (tb->e[i].serial == serial) { slot = i; break; }
        if (!tb->e[i].serial) { slot = i; oldest = 0; }
        else if (tb->e[i].used < oldest) { oldest = tb->e[i].used; slot = i; }
    }
    if (slot < 0) slot = 0;
    tb->e[slot] = (TotkColorTagEntry){serial, frame, ++tb->clock, tag};
    if (tag == TOTK_COLOR_SRC_PQ) { tb->has_pq = 1; tb->last_pq_frame = frame; }
}
static inline int totk_color_tag_get(const TotkColorTagTable *tb, uint64_t serial) {
    if (!tb || !serial) return TOTK_COLOR_SRC_SDR;
    for (int i = 0; i < TOTK_COLOR_TAG_SLOTS; i++)
        if (tb->e[i].serial == serial) return tb->e[i].tag;
    return TOTK_COLOR_SRC_SDR;
}
static inline void totk_color_tag_clear(TotkColorTagTable *tb, uint64_t serial, uint64_t frame) {
    if (!tb || !serial) return;
    for (int i = 0; i < TOTK_COLOR_TAG_SLOTS; i++) {
        if (tb->e[i].serial == serial) {
            tb->e[i].frame = frame; tb->e[i].tag = TOTK_COLOR_SRC_SDR; tb->e[i].used = ++tb->clock;
            return;
        }
    }
}
/* Clear a target's PQ tag on a color clear ONLY when all RGB channels are written ((mask & 7) == 7)
 * across the full base surface (level 0, layer 0, full width x height). Partial/alpha-only/no-op clears preserve PQ. */
static inline void totk_color_tag_clear_color(TotkColorTagTable *tb, uint64_t serial, uint64_t frame,
                                              unsigned mask, int is_base, int full_rect) {
    if (!tb || !serial || !is_base || !full_rect || (mask & 7u) != 7u) return;
    totk_color_tag_clear(tb, serial, frame);
}
/* Stamp PQ when a verified PQ shader encodes a draw into the target. On a non-PQ encoded draw:
 * - Only a verified fullscreen SDR replacement shader (totk_hdr_is_sdr_replace_shader_key) with full-surface opaque
 *   state clears a PQ tag written earlier in the SAME frame (never guessing fullscreen coverage from vertex count 3/4/6).
 * - Other same-frame draws (UI blends, small opaque triangles/meshes) preserve the PQ tag, while a non-PQ draw in a
 *   newer frame clears stale PQ left over from an earlier frame when SDR rendering resumes. */
static inline int totk_color_tag_note_draw(TotkColorTagTable *tb, uint64_t serial, uint64_t frame,
                                           const char *fs_key, int full_opaque_state) {
    if (!tb || !serial) return 0;
    if (totk_hdr_is_pq_shader_key(fs_key)) {
        totk_color_tag_set(tb, serial, frame, TOTK_COLOR_SRC_PQ);
        return 1;
    }
    int verified_sdr_replace = full_opaque_state && totk_hdr_is_sdr_replace_shader_key(fs_key);
    for (int i = 0; i < TOTK_COLOR_TAG_SLOTS; i++) {
        if (tb->e[i].serial == serial) {
            if (tb->e[i].tag == TOTK_COLOR_SRC_PQ && (verified_sdr_replace || tb->e[i].frame != frame)) {
                tb->e[i].frame = frame; tb->e[i].tag = TOTK_COLOR_SRC_SDR; tb->e[i].used = ++tb->clock;
            }
            break;
        }
    }
    return 0;
}
static inline void totk_color_tag_copy(TotkColorTagTable *tb, uint64_t src_serial, uint64_t dst_serial, uint64_t frame) {
    if (!tb || !dst_serial) return;
    int tag = totk_color_tag_get(tb, src_serial);
    if (tag != TOTK_COLOR_SRC_SDR) totk_color_tag_set(tb, dst_serial, frame, tag);
    else totk_color_tag_clear(tb, dst_serial, frame);
}
/* Propagate/clear target color-source tag ONLY after a validated texture-to-texture copy completes.
 * Only a full-surface base-level/layer-0 overwrite may update the whole-target tag: partial sub-rect
 * blits (e.g., UI overlays) preserve an existing PQ tag, while a full SDR overwrite clears stale PQ. */
static inline void totk_color_tag_copy_region(TotkColorTagTable *tb, uint64_t src_serial, uint64_t dst_serial,
                                              uint64_t frame, int src_is_base, int full_base_overwrite) {
    if (!tb || !dst_serial || !full_base_overwrite) return;
    totk_color_tag_copy(tb, src_is_base ? src_serial : 0, dst_serial, frame);
}
static inline int totk_color_tag_pq_recent(const TotkColorTagTable *tb, uint64_t cur_frame) {
    return tb && tb->has_pq && cur_frame >= tb->last_pq_frame && (cur_frame - tb->last_pq_frame) <= 2;
}
static inline float totk_hdr_uniform_snapshot(TotkHDRUniform *out,float headroom,int enabled) {
    float p[TOTK_HDR_PARAMETER_COUNT];
    for(int i=0;i<TOTK_HDR_PARAMETER_COUNT;i++)p[i]=totk_hdr_parameters[i].initial;
#if defined(TOTK_HDR_MAC) && !defined(TOTK_HDR_FRONTEND)
    if(front_hdr_parameters)front_hdr_parameters(p);
#endif
    float peak=fmaxf(headroom,1);
    if(p[TOTK_HDR_PEAK]>0)peak=fminf(peak,fmaxf(p[TOTK_HDR_PEAK],1));
    float scene=fminf(p[TOTK_HDR_GAME_WHITE],peak),ui=fminf(p[TOTK_HDR_UI_WHITE],peak);
    *out=(TotkHDRUniform){{enabled?1.0f:0.0f,peak/scene,scene/ui,ui,
        exp2f(p[TOTK_HDR_EXPOSURE]),p[TOTK_HDR_HIGHLIGHTS],p[TOTK_HDR_SHADOWS],p[TOTK_HDR_CONTRAST],
        p[TOTK_HDR_SATURATION],p[TOTK_HDR_BLOOM],p[TOTK_HDR_SDR_PIVOT],p[TOTK_HDR_HUE],
        p[TOTK_HDR_PURITY],p[TOTK_HDR_VANILLA_SATURATION],0,0}};
    return peak;
}
