#ifndef NVN_PRESENT_REPEAT_H
#define NVN_PRESENT_REPEAT_H
/* A locked 60 on a display that can vary its refresh (ProMotion, Adaptive-Sync) running at 120, 180 or 240 Hz: the display
   link's callback shows the last picture again at a refresh with no new one (nvn_mtl.m present_again), so macOS gets a
   picture at every refresh. Given one at every second refresh, ProMotion shows them for 12.5 and 20.8 ms in turn for tens
   of seconds at a time (Ocarina of Time, M4 Max, 2026-12-27). A fixed display can only show whole refreshes and needs none
   of this; at a rate 60 does not divide (144, 165 Hz) nothing changes. Pure C: tests/present_repeat_probe.c. */
#include <stdint.h>
#include "nvn_present_hold.h"

/* The refreshes each picture is up for, or 0: do not repeat. */
static inline int nvn_repeat_ticks(int hz, int variable, double period) {
    if (!variable || hz < 120 || hz % 60) return 0;
    return nvn_link_hold_ticks(period, 1.0 / hz) == hz / 60 ? hz / 60 : 0;
}
/* The hold keeps each picture up for its whole time, so a late picture moves all the later ones back. The delay cannot add
   up: the newest picture takes the place of any still waiting, so none waits longer than one picture's time. What is left
   is given back: once every one of the last NVN_GIVE_BACK_N pictures had more than a refresh to spare, both in the queue
   and between the end of its copy and its target, one picture goes up a refresh early. */
#define NVN_GIVE_BACK_N 60
#define NVN_GIVE_BACK_MARGIN 0.002
typedef struct { int n; } nvn_give_back;
static inline void nvn_give_back_note(nvn_give_back *g, double waited, double copy_ahead, double tick) {
    g->n = waited > tick + NVN_GIVE_BACK_MARGIN && copy_ahead > tick + NVN_GIVE_BACK_MARGIN ? g->n + 1 : 0;
}
/* 1: the hold may let the next picture take this tick (target tts), one refresh before its time. shown: the last one's target. */
static inline int nvn_give_back_take(nvn_give_back *g, double tts, double shown, int ticks, double tick) {
    if (g->n < NVN_GIVE_BACK_N || ticks < 2 || shown <= 0 || tts < shown + (ticks - 1) * tick - 0.001) return 0;
    g->n = 0; return 1;
}
/* With a picture at every refresh the display's queue has no gap to empty in: once it is a picture too long, every copy waits
   a refresh longer for its drawable and every picture goes up a refresh late, for good (40 % uneven, 38 of 720 lost, 14 ms
   more delay; 2026-12-27). So a repeat is left out when the picture before the last one went up late: 1 = leave it out. At
   most one in NVN_DRAIN_EVERY pictures, for the next ones to show whether it helped. shown: when that picture went up (0: not
   yet known); 4 ms late is ProMotion's own unevenness, not the queue. */
#define NVN_DRAIN_EVERY 4
typedef struct { uint64_t at; } nvn_drain;
static inline int nvn_drain_take(nvn_drain *d, uint64_t ticket, double target, double shown, double now, double tick) {
    if (target <= 0 || shown < 0 || (d->at && ticket < d->at + NVN_DRAIN_EVERY)) return 0;
    if ((shown > 0 ? shown : now) - target < 0.75 * tick) return 0;
    d->at = ticket; return 1;
}

/* Packed lock-free 64-bit display capability snapshot (frontend.m -> nvn_mtl.m):
   bits 0..15: display_hz, bits 16..31: physical_hz, bit 32: holds80, bit 33: variable, bit 34: valid, bits 35..63: gen. */
typedef struct { int display_hz, physical_hz, holds80, variable, valid; uint32_t gen; } nvn_display_snap;
static inline uint64_t nvn_display_snap_pack(int display_hz, int physical_hz, int holds80, int variable, int valid, uint32_t gen) {
    uint64_t dh = (uint64_t)(display_hz > 0 && display_hz < 65535 ? display_hz : 0);
    uint64_t ph = (uint64_t)(physical_hz > 0 && physical_hz < 65535 ? physical_hz : 0);
    return dh | (ph << 16) | ((uint64_t)(holds80 != 0) << 32) | ((uint64_t)(variable != 0) << 33) | ((uint64_t)(valid != 0) << 34) | ((uint64_t)(gen & 0x1fffffffu) << 35);
}
static inline nvn_display_snap nvn_display_snap_unpack(uint64_t w) {
    nvn_display_snap s;
    s.display_hz = (int)(w & 0xffffu);
    s.physical_hz = (int)((w >> 16) & 0xffffu);
    s.holds80 = (int)((w >> 32) & 1u);
    s.variable = (int)((w >> 33) & 1u);
    s.valid = (int)((w >> 34) & 1u);
    s.gen = (uint32_t)(w >> 35);
    return s;
}
/* Effective physical display refresh rate from a snapshot: prefers physical_hz, falling back to display_hz only if 0. */
static inline int nvn_display_snap_physical_hz(nvn_display_snap s) {
    if (!s.valid) return 0;
    return s.physical_hz > 0 ? s.physical_hz : s.display_hz;
}
/* Unified display-link rate calculation (used by BOTH mtl_link_hz() and metalDisplayLink:needsUpdate: so requested
   link rate and tick duration can never disagree). */
static inline int nvn_resolve_link_hz(nvn_display_snap s, int even_link_hz, int pair_40_enabled, int mfx_is_40) {
    int hz = nvn_display_snap_physical_hz(s);
    if (!s.valid || hz <= 0) return 0;
    if (s.holds80 && hz == 120 && even_link_hz > 0) return even_link_hz;
    if (pair_40_enabled) return nvn_pair_link_hz(hz, mfx_is_40 ? 40 : 0, s.holds80);
    return hz;
}

/* Repeat candidate lifecycle and ring-slot ownership state (all accessed under g_pq_mu in nvn_mtl.m).
   Enforces:
   - Producer invalidates last_ring BEFORE claiming a slot if ring == last_ring (eliminates off->on toggle reuse race).
   - Consumer publishes last_ring ONLY AFTER successful submission with matching ticket & lifecycle generation.
   - Consumer verifies tk[ring] == last_tk, lifecycle generation, and monotonic NVN_REPEAT_MAX_NS age before repeating. */
#define NVN_REPEAT_MAX_NS 50000000ull   /* 0.05 s monotonic expiration */
typedef struct {
    int last_ring, run, suspending;
    uint64_t last_tk, last_gen, last_ns;
    double last_period;
    int last_crop[4];
} nvn_repeat_state;
static inline void nvn_repeat_invalidate(nvn_repeat_state *r) {
    r->last_ring = -1; r->last_tk = 0; r->last_gen = 0; r->last_ns = 0; r->last_period = 0; r->run = 0;
}
static inline int nvn_repeat_claim_slot(nvn_repeat_state *r, uint64_t *tk, const int *busy, int n, uint64_t pq_read, int repeat_on) {
    int ring = -1;
    for (int i = 0; i < n && ring < 0; i++)
        if (tk[i] <= pq_read && !busy[i] && !(i == r->last_ring && repeat_on)) ring = i;
    if (ring >= 0) {
        if (ring == r->last_ring) nvn_repeat_invalidate(r);
        tk[ring] = UINT64_MAX;
    }
    return ring;
}
static inline int nvn_repeat_publish(nvn_repeat_state *r, int submitted, int interp, int ring, int n,
                                     const uint64_t *tk, uint64_t ticket, double period, const int crop[4],
                                     uint64_t gen0, uint64_t cur_gen, uint64_t now_ns, int repeat_on) {
    if (!submitted || interp >= 0 || ring < 0 || ring >= n || r->suspending || !repeat_on ||
        !ticket || ticket == UINT64_MAX || tk[ring] != ticket || cur_gen != gen0) {
        nvn_repeat_invalidate(r);
        return 0;
    }
    r->last_ring = ring; r->last_tk = ticket; r->last_period = period; r->last_gen = gen0;
    r->last_ns = now_ns; r->run = 0;
    for (int i = 0; i < 4; i++) r->last_crop[i] = crop ? crop[i] : 0;
    return 1;
}
static inline int nvn_repeat_can_use(nvn_repeat_state *r, const uint64_t *tk, int n, int has_tex,
                                     uint64_t cur_gen, uint64_t now_ns, int hz, int discarding) {
    int ring = r->last_ring;
    if (r->suspending || discarding || ring < 0 || ring >= n || !r->last_tk || r->last_tk == UINT64_MAX ||
        tk[ring] != r->last_tk || !has_tex || r->last_gen != cur_gen ||
        !r->last_ns || now_ns < r->last_ns || now_ns - r->last_ns > NVN_REPEAT_MAX_NS ||
        (hz > 0 && (double)r->run >= 0.05 * (double)hz)) {
        nvn_repeat_invalidate(r);
        return 0;
    }
    return 1;
}

/* Output upscale cache key: ties the reused upscaled texture to exact ticket, lifecycle gen, crop, viewport, and mode. */
typedef struct { uint64_t ticket, gen; uint32_t cx, cy, cw, ch, vp_w, vp_h, target; int enabled; } nvn_outup_key;
static inline int nvn_outup_key_match(const nvn_outup_key *a, const nvn_outup_key *b) {
    return a->ticket && a->ticket == b->ticket && a->gen == b->gen &&
           a->cx == b->cx && a->cy == b->cy && a->cw == b->cw && a->ch == b->ch &&
           a->vp_w == b->vp_w && a->vp_h == b->vp_h && a->target == b->target && a->enabled == b->enabled;
}

/* Monotonic presentation-time ring slot: prevents delayed async presentedHandler callbacks from overwriting newer tickets. */
typedef struct { uint64_t n; double t; } nvn_pres_ent;
static inline void nvn_pres_store_slot(nvn_pres_ent *ring, unsigned size, uint64_t n, double t) {
    nvn_pres_ent *slot = &ring[n % size];
    if (n >= slot->n) { slot->n = n; slot->t = t; }
}
static inline double nvn_pres_load_slot(const nvn_pres_ent *ring, unsigned size, uint64_t n) {
    nvn_pres_ent e = ring[n % size];
    return e.n == n ? e.t : 0;
}

#ifndef NVN_POLICY_HELPERS
#define NVN_POLICY_HELPERS
static inline int nvn_bench_frames_active(const char *bench_env) { return bench_env && bench_env[0] != '\0'; }
static inline int nvn_policy_active(int runtime_flag, const char *override_env, int default_on, const char *bench_env) {
    int has_env = override_env && override_env[0] != '\0';
    int env_on = has_env ? !(override_env[0] == '0' && override_env[1] == '\0') : 0;
    if (nvn_bench_frames_active(bench_env) && !env_on) return 0;
    if (runtime_flag >= 0) return runtime_flag != 0;
    return has_env ? env_on : (default_on != 0);
}
static inline int nvn_policy_enabled(const char *override_env, int default_on, const char *bench_env) {
    return nvn_policy_active(-1, override_env, default_on, bench_env);
}
#endif
#endif
