/* nvn_present_repeat.h with the hold, on simulated timelines: a locked 60 on its own clock, handed over with jitter, late
   frames and a heavy stretch, on displays of several rates.
   Also deterministically tests R3 #2 (toggle off->on slot claim/fill race, resize, failed submit), R3 #3 (lifecycle gen,
   monotonic 50 ms expiration, suspend/discard, output_upscale key), R3 #4 (monotonic pres_ent ring wrap guard), and
   P2 (packed atomic display snapshot & TOTK_BENCH_FRAMES isolation).
   Prints one line a case; exits 1 on any failure. */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include "nvn_present_repeat.h"
static double u(void) { return rand() / (double)RAND_MAX; }

/* R3 #2 deterministic cross-thread test: producer pauses between slot claim (repeat=0) and fill while consumer toggles
   repeat off->on on an empty tick and tries to repeat. */
typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    nvn_repeat_state rep;
    uint64_t tk[5];
    int busy[5], tex_ok[5], stage, consumer_used_slot;
} claim_race_ctx;

static void *claim_race_producer(void *arg) {
    claim_race_ctx *c = (claim_race_ctx *)arg;
    pthread_mutex_lock(&c->mu);
    /* Repeat is OFF: producer claims slot 0 (which was last_ring!) */
    int ring = nvn_repeat_claim_slot(&c->rep, c->tk, c->busy, 5, 10, 0);
    if (ring != 0 || c->rep.last_ring != -1 || c->tk[0] != UINT64_MAX) {
        c->consumer_used_slot = 99;
        pthread_cond_broadcast(&c->cv);
        pthread_mutex_unlock(&c->mu);
        return NULL;
    }
    /* Pause between claim and texture resize/fill */
    c->stage = 1;
    pthread_cond_broadcast(&c->cv);
    while (c->stage < 2) pthread_cond_wait(&c->cv, &c->mu);
    /* Simulate resize: temporarily clear texture while unlocked, then restore */
    c->tex_ok[0] = 0;
    pthread_mutex_unlock(&c->mu);
    pthread_mutex_lock(&c->mu);
    c->tex_ok[0] = 1;
    c->tk[0] = 11;
    c->stage = 3;
    pthread_cond_broadcast(&c->cv);
    pthread_mutex_unlock(&c->mu);
    return NULL;
}

/* R3 #3 (R2) deterministic cross-thread test: normal submit captures gen0 and increments inflight INSIDE dequeue lock,
   then pauses before encode while present_drop_for_suspend() runs on another thread. Proves:
   (a) suspend blocks while inflight > 0 (both during encode pause AND while GPU feedback is pending), and
   (b) the lifecycle gen bump performed by suspend causes nvn_repeat_publish() to reject the old frame cleanly. */
typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    nvn_repeat_state rep;
    uint64_t gen, tk[5], pq_read, pq_in, pq_done;
    int inflight, stage, suspend_entered, suspend_done, published_old, early_return;
} suspend_drain_ctx;

static void *suspend_drain_thread(void *arg) {
    suspend_drain_ctx *c = (suspend_drain_ctx *)arg;
    pthread_mutex_lock(&c->mu);
    c->rep.suspending = 1;
    nvn_repeat_invalidate(&c->rep);
    c->gen++;
    c->pq_read = c->pq_in;
    c->suspend_entered = 1;
    pthread_cond_broadcast(&c->cv);
    while (c->inflight) pthread_cond_wait(&c->cv, &c->mu);
    if (c->stage < 3) c->early_return = 1;
    if (c->pq_done < c->pq_in) c->pq_done = c->pq_in;
    c->rep.suspending = 0;
    c->suspend_done = 1;
    pthread_cond_broadcast(&c->cv);
    pthread_mutex_unlock(&c->mu);
    return NULL;
}

static int test_normal_submit_suspend_drain(void) {
    suspend_drain_ctx c = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, { .last_ring = -1 }, 10, {1, 0, 0, 0, 0}, 0, 1, 0, 0, 0, 0, 0, 0, 0 };
    const int crop[4] = {0, 0, 1920, 1080};
    /* Normal submit dequeues ticket 1: captures gen0 and increments inflight INSIDE g_pq_mu */
    pthread_mutex_lock(&c.mu);
    c.pq_read = 1;
    uint64_t gen0 = c.gen;
    c.inflight++;
    c.stage = 1;
    pthread_mutex_unlock(&c.mu);

    /* Launch suspend/drain right in the window between dequeue and present_now() encode */
    pthread_t th;
    pthread_create(&th, NULL, suspend_drain_thread, &c);
    pthread_mutex_lock(&c.mu);
    while (!c.suspend_entered) pthread_cond_wait(&c.cv, &c.mu);
    /* Suspend must STILL be blocked because encoding ref holds inflight == 1 */
    if (c.suspend_done) { pthread_mutex_unlock(&c.mu); pthread_join(th, NULL); puts("FAIL suspend returned before encode"); return 1; }
    pthread_mutex_unlock(&c.mu);

    /* Simulate present_now() committing to GPU (+1 GPU ref -> inflight == 2) then returning to callback */
    pthread_mutex_lock(&c.mu);
    c.inflight++;   /* GPU completion ref */
    c.stage = 2;
    /* Callback post-present_now: publish must reject because gen bumped (gen0=10 != cur_gen=11) */
    c.published_old = nvn_repeat_publish(&c.rep, 1, -1, 0, 5, c.tk, 1, 1.0 / 60, crop, gen0, c.gen, 4000000000ull, 1);
    c.inflight--;   /* release encoding ref -> inflight == 1 (GPU still running) */
    pthread_cond_broadcast(&c.cv);
    if (c.suspend_done) { pthread_mutex_unlock(&c.mu); pthread_join(th, NULL); puts("FAIL suspend returned before GPU done"); return 1; }
    /* Now GPU completion arrives -> inflight drops to 0 */
    c.stage = 3;
    c.inflight--;
    pthread_cond_broadcast(&c.cv);
    while (!c.suspend_done) pthread_cond_wait(&c.cv, &c.mu);
    pthread_mutex_unlock(&c.mu);
    pthread_join(th, NULL);
    if (c.early_return || c.published_old || c.rep.last_ring != -1) {
        printf("FAIL normal-submit suspend drain (early=%d pub=%d last=%d)\n", c.early_return, c.published_old, c.rep.last_ring);
        return 1;
    }
    return 0;
}

static int test_r3_invariants(void) {
    int bad = test_normal_submit_suspend_drain();
    /* 1. R3 #2: deterministic off->on toggle race pausing between slot claim and fill */
    {
        claim_race_ctx c = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, { .last_ring = -1 }, {0}, {0}, {1,1,1,1,1}, 0, 0 };
        const int crop[4] = {0, 0, 1920, 1080};
        c.tk[0] = 10;
        if (!nvn_repeat_publish(&c.rep, 1, -1, 0, 5, c.tk, 10, 1.0 / 60, crop, 1, 1, 1000000000ull, 1)) { puts("FAIL r3 publish setup"); bad = 1; }
        pthread_t th;
        pthread_create(&th, NULL, claim_race_producer, &c);
        pthread_mutex_lock(&c.mu);
        while (c.stage < 1) pthread_cond_wait(&c.cv, &c.mu);
        /* Repeat toggled back ON while producer is paused between claim and fill! */
        int can = nvn_repeat_can_use(&c.rep, c.tk, 5, c.tex_ok[0], 1, 1008333333ull, 120, 0);
        if (can) c.consumer_used_slot = 1;
        c.stage = 2;
        pthread_cond_broadcast(&c.cv);
        while (c.stage < 3) pthread_cond_wait(&c.cv, &c.mu);
        pthread_mutex_unlock(&c.mu);
        pthread_join(th, NULL);
        if (c.consumer_used_slot) { printf("FAIL r3 off->on claim/fill race (%d)\n", c.consumer_used_slot); bad = 1; }
    }
    /* 2. R3 #2: failed submit must NEVER publish last_ring, and must invalidate any previous candidate */
    {
        nvn_repeat_state r = { .last_ring = -1 };
        uint64_t tk[5] = {10, 11, 0, 0, 0};
        const int crop[4] = {0, 0, 1920, 1080};
        if (!nvn_repeat_publish(&r, 1, -1, 0, 5, tk, 10, 1.0 / 60, crop, 2, 2, 2000000000ull, 1)) { puts("FAIL publish ok"); bad = 1; }
        if (nvn_repeat_publish(&r, 0, -1, 1, 5, tk, 11, 1.0 / 60, crop, 2, 2, 2016666666ull, 1) || r.last_ring != -1) {
            puts("FAIL failed submit published last"); bad = 1;
        }
        /* Ticket mismatch (slot reclaimed / UINT64_MAX) must fail nvn_repeat_can_use */
        if (!nvn_repeat_publish(&r, 1, -1, 0, 5, tk, 10, 1.0 / 60, crop, 2, 2, 2000000000ull, 1)) { puts("FAIL publish ok 2"); bad = 1; }
        tk[0] = UINT64_MAX;
        if (nvn_repeat_can_use(&r, tk, 5, 1, 2, 2008333333ull, 120, 0) || r.last_ring != -1) {
            puts("FAIL can_use accepted UINT64_MAX slot"); bad = 1;
        }
    }
    /* 3. R3 #3: lifecycle gen bump, monotonic 50 ms expiration (10 s minimized), suspend/discard, output_upscale key */
    {
        nvn_repeat_state r = { .last_ring = -1 };
        uint64_t tk[5] = {20, 0, 0, 0, 0};
        const int crop[4] = {0, 0, 1920, 1080};
        /* Generation bumped mid-submit -> publish rejected */
        if (nvn_repeat_publish(&r, 1, -1, 0, 5, tk, 20, 1.0 / 60, crop, 5, 6, 3000000000ull, 1) || r.last_ring != -1) {
            puts("FAIL publish ignored lifecycle gen mismatch"); bad = 1;
        }
        /* Generation bumped after publish -> can_use rejected */
        if (!nvn_repeat_publish(&r, 1, -1, 0, 5, tk, 20, 1.0 / 60, crop, 6, 6, 3000000000ull, 1)) { puts("FAIL publish gen 6"); bad = 1; }
        if (nvn_repeat_can_use(&r, tk, 5, 1, 7, 3008333333ull, 120, 0) || r.last_ring != -1) {
            puts("FAIL can_use ignored lifecycle gen bump"); bad = 1;
        }
        /* 10 s minimized with run == 0 -> monotonic NVN_REPEAT_MAX_NS rejects stale frame */
        if (!nvn_repeat_publish(&r, 1, -1, 0, 5, tk, 20, 1.0 / 60, crop, 7, 7, 3000000000ull, 1)) { puts("FAIL publish gen 7"); bad = 1; }
        if (nvn_repeat_can_use(&r, tk, 5, 1, 7, 13000000000ull, 120, 0) || r.last_ring != -1) {
            puts("FAIL can_use replayed 10s stale frame"); bad = 1;
        }
        /* Suspending / discarding rejects */
        if (!nvn_repeat_publish(&r, 1, -1, 0, 5, tk, 20, 1.0 / 60, crop, 7, 7, 3000000000ull, 1)) { puts("FAIL publish gen 7b"); bad = 1; }
        r.suspending = 1;
        if (nvn_repeat_can_use(&r, tk, 5, 1, 7, 3008333333ull, 120, 0)) { puts("FAIL can_use allowed during suspend"); bad = 1; }
        r.suspending = 0;
        if (!nvn_repeat_publish(&r, 1, -1, 0, 5, tk, 20, 1.0 / 60, crop, 7, 7, 3000000000ull, 1)) { puts("FAIL publish gen 7c"); bad = 1; }
        if (nvn_repeat_can_use(&r, tk, 5, 1, 7, 3008333333ull, 120, 1)) { puts("FAIL can_use allowed during discard"); bad = 1; }
        /* output_upscale cache key: must match ticket, gen, crop, viewport, target, enabled */
        nvn_outup_key k0 = { 20, 7, 0, 0, 1920, 1080, 2560, 1440, 0, 1 };
        nvn_outup_key k_same = k0, k_resize = k0, k_tk = k0, k_gen = k0, k_off = k0;
        k_resize.vp_w = 3440; k_tk.ticket = 21; k_gen.gen = 8; k_off.enabled = 0;
        if (!nvn_outup_key_match(&k0, &k_same) || nvn_outup_key_match(&k0, &k_resize) ||
            nvn_outup_key_match(&k0, &k_tk) || nvn_outup_key_match(&k0, &k_gen) || nvn_outup_key_match(&k0, &k_off)) {
            puts("FAIL output_upscale cache key guard"); bad = 1;
        }
    }
    /* 4. R3 #4: monotonic pres_ent slot guard against delayed wrapped callbacks */
    {
        nvn_pres_ent ring[16] = {{0}};
        nvn_pres_store_slot(ring, 16, 5, 1.0);
        nvn_pres_store_slot(ring, 16, 21, 2.0);   /* wraps onto same slot (21 % 16 == 5) */
        nvn_pres_store_slot(ring, 16, 5, 9.9);    /* delayed callback for older ticket 5 must NOT overwrite ticket 21 */
        if (nvn_pres_load_slot(ring, 16, 21) != 2.0 || nvn_pres_load_slot(ring, 16, 5) != 0.0) {
            puts("FAIL pres_ent monotonic wrap guard"); bad = 1;
        }
    }
    /* 5. P2 + R2: packed atomic display snapshot round-trip, physical_hz fallback, invalid screen, and unified 40+40 link Hz */
    {
        uint64_t w = nvn_display_snap_pack(120, 120, 1, 1, 1, 42);
        nvn_display_snap s = nvn_display_snap_unpack(w);
        if (s.display_hz != 120 || s.physical_hz != 120 || nvn_display_snap_physical_hz(s) != 120 ||
            !s.holds80 || !s.variable || !s.valid || s.gen != 42) {
            puts("FAIL display_snap pack/unpack"); bad = 1;
        }
        /* R2 #2: valid=1, display_hz=0, physical_hz=120 must resolve physical Hz to 120 (never 0) */
        uint64_t w0 = nvn_display_snap_pack(0, 120, 1, 1, 1, 44);
        nvn_display_snap s0 = nvn_display_snap_unpack(w0);
        if (nvn_display_snap_physical_hz(s0) != 120) { puts("FAIL display_snap physical_hz fallback"); bad = 1; }
        /* R2 #3: unified 40+40 pairing helper must agree for even==0, holds80==1, physical_hz==120, 40+40 -> 80 Hz */
        if (nvn_resolve_link_hz(s, 0, 1, 1) != 80 || nvn_resolve_link_hz(s0, 0, 1, 1) != 80 ||
            nvn_resolve_link_hz(s, 0, 0, 1) != 120 || nvn_resolve_link_hz(s, 0, 1, 0) != 120 ||
            nvn_resolve_link_hz(s, 48, 1, 1) != 48 || nvn_resolve_link_hz(s, 80, 0, 0) != 80) {
            puts("FAIL nvn_resolve_link_hz unified 40+40 pairing"); bad = 1;
        }
        uint64_t inv = nvn_display_snap_pack(0, 0, 0, 0, 0, 43);
        nvn_display_snap si = nvn_display_snap_unpack(inv);
        if (si.valid || si.gen != 43 || si.display_hz != 0 || nvn_display_snap_physical_hz(si) != 0 ||
            nvn_resolve_link_hz(si, 80, 1, 1) != 0) { puts("FAIL display_snap invalid"); bad = 1; }
    }
    return bad;
}

int main(void) {
    int bad = test_r3_invariants();
    const double P = 1.0 / 60;
    static const struct { int hz, variable, ticks; } fit[] = {{120,1,2},{180,1,3},{240,1,4},{120,0,0},{60,0,0},{60,1,0},{100,1,0},{144,1,0},{165,1,0}};
    for (unsigned i = 0; i < sizeof fit / sizeof *fit; i++) if (nvn_repeat_ticks(fit[i].hz, fit[i].variable, P) != fit[i].ticks) { printf("FAIL %d Hz variable %d\n", fit[i].hz, fit[i].variable); bad = 1; }
    if (nvn_repeat_ticks(120, 1, 1.0 / 165) || nvn_repeat_ticks(120, 1, 1.0 / 40) || nvn_repeat_ticks(120, 1, 1.0 / 30)) { puts("FAIL only a locked 60"); bad = 1; }
    static const char *names[] = {"steady", "every 40th late", "ten heavy seconds, then steady", "three late in a row"};
    for (int hz = 120; hz <= 240; hz += 60) for (int c = 0; c < 4; c++) {
        srand(7); enum { N = 6000 }; static double in[N]; const double T = 1.0 / hz;
        double win[5] = {0}, game_time = 0; unsigned wn = 0, wi = 0;
        for (int i = 0; i < N; i++) {
            double late = c == 1 && i % 40 == 0 ? 0.014 : c == 2 && i > 1000 && i < 1600 && i % 3 == 0 ? 0.020 : c == 3 && i >= 1000 && i < 1003 ? 0.015 * (i - 999) : 0;
            in[i] = i * P + 0.0045 + (u() - 0.5) * 0.004 + late; if (i && in[i] < in[i - 1]) in[i] = in[i - 1] + 1e-5;
            if (i > 0) {
                double dt = in[i] - in[i - 1];
                if (dt > 0.25 || dt < 0.001) { wn = wi = 0; }
                else {
                    if (dt > 1.0 / 15.0) dt = 1.0 / 15.0;
                    win[wi++ % 5] = dt; if (wn < 5) wn++;
                    double sum = 0; for (unsigned j = 0; j < wn; j++) sum += win[j];
                    game_time += sum / wn;
                }
            }
        }
        double speed_ratio = game_time / (in[N - 1] - in[0]);
        nvn_hold_state h = {0}; nvn_give_back g = {0}; int next = 0, last = -1, shown = 0, uneven = 0, dropped = 0, early = 0; double up = 0, worst = 0, tail = 0, first = 0; int nt = 0, nf = 0;
        for (long k = 1; next < N || last < N - 1; k++) {
            double now = k * T, tts = now + 2 * T; while (next < N && in[next] <= now) next++;
            if (next - 1 == last) continue;
            int n = next - 1, e = nvn_give_back_take(&g, tts, h.game_tts, hz / 60, T);
            if (!e && nvn_hold_skip(&h, tts, P, T, 0, 0)) continue;
            early += e; dropped += n - last - 1; double wait = now - in[n]; if (wait > worst) worst = wait;
            if (shown++ && fabs(tts - up - P) > T / 2) uneven++;
            if (n > 200 && n < 900) { first += wait; nf++; } if (n > N - 1500) { tail += wait; nt++; }
            nvn_give_back_note(&g, wait, 2 * T, T); nvn_hold_note_first(&h, tts, n + 1); nvn_hold_note_game(&h, tts, n + 1); up = tts; last = n;
        }
        printf("%3d Hz %-31s uneven %4d of %d, dropped %3d, given back %2d; wait: worst %4.1f ms, start %4.1f, end %4.1f; speed %.4fx\n", hz, names[c], uneven, shown, dropped, early, worst * 1e3, first / nf * 1e3, tail / nt * 1e3, speed_ratio);
        if (worst > P + 0.0005) { puts("FAIL a picture waited longer than one picture's time"); bad = 1; }
        if (c != 1 && tail / nt > first / nf + T + 0.002) { puts("FAIL the delay stayed"); bad = 1; }
        if (c == 0 && uneven > shown / 200) { puts("FAIL a steady game is shown unevenly"); bad = 1; }
        if ((c == 0 || c == 3) && fabs(speed_ratio - 1.0) > 0.002) { puts("FAIL real-time frame step drifted"); bad = 1; }
    }
    /* the display's queue: every copy waits for a drawable, so a queue a picture too long stays so while every refresh is filled */
    for (int hz = 120; hz <= 240; hz += 60) for (int fix = 0; fix < 2; fix++) {
        const double T = 1.0 / hz; const int step = hz / 60; int depth = 0, late = 0, tail = 0; nvn_drain d = {0}; double shown[2] = {0}, target[2] = {0};
        for (uint64_t n = 1; n <= 1200; n++) {
            double now = n * P; if (n == 300 || n == 700) depth++;          // a hitch makes it one longer
            target[1] = target[0]; shown[1] = shown[0]; target[0] = now + 2 * T; shown[0] = target[0] + depth * T;
            if (depth) { late++; tail += n > 1000; }
            for (int r = 1; r < step; r++) {
                double at = now + r * T;
                if (fix && n > 1 && nvn_drain_take(&d, n, target[1], shown[1] <= at ? shown[1] : 0, at, T) && depth) depth--;
            }
        }
        printf("%3d Hz queue one too long, %-14s late %4d of 1200, at the end %3d\n", hz, fix ? "with the fix:" : "without:", late, tail);
        if (fix ? tail || late > 20 : !tail) { puts("FAIL the queue"); bad = 1; }
    }
    return bad;
}
