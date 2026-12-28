/* nvn_present_repeat.h with the hold, on simulated timelines: a locked 60 on its own clock, handed over with jitter, late
   frames and a heavy stretch, on displays of several rates. Also verifies that a 5-frame rolling mean real-time frame step
   (ns2_edition_patches.h) tracks the game's real 60 Hz presents at 1.000x real-time regardless of repeated display refreshes.
   Prints one line a case; exits 1 when a picture waits longer than one picture's time, or a late frame's delay is not given back. */
#include <stdio.h>
#include <stdlib.h>
#include "nvn_present_repeat.h"
static double u(void) { return rand() / (double)RAND_MAX; }
int main(void) {
    int bad = 0; const double P = 1.0 / 60;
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
    /* Regression (#1): present_repeat ring-slot ownership under toggle-off + reclaim + toggle-on and failed submits */
    {
        uint64_t pring_tk[5] = {0, 0, 0, 0, 0};
        const int crop[4] = {0, 0, 1920, 1080};
        nvn_repeat_slot slot = {.ring = -1};
        /* 1. Publish after submit succeeds with matching ticket -> valid */
        pring_tk[2] = 42;
        nvn_repeat_slot_publish(&slot, 2, 42, pring_tk, P, crop);
        if (!nvn_repeat_slot_valid(&slot, pring_tk) || slot.ring != 2 || slot.ticket != 42 || slot.crop[2] != 1920) {
            puts("FAIL repeat_slot publish"); bad = 1;
        }
        /* 2. Toggle off, reclaim slot 2 (now being overwritten), toggle back on -> must NOT be valid */
        nvn_repeat_slot_reclaim(&slot, 2, pring_tk);
        if (slot.ring != -1 || slot.ticket != 0 || pring_tk[2] != UINT64_MAX || nvn_repeat_slot_valid(&slot, pring_tk)) {
            puts("FAIL repeat_slot reclaim"); bad = 1;
        }
        /* 3. Even if slot 2 gets a new ticket 43, a stale repeat_slot referencing 42 must be rejected */
        slot.ring = 2; slot.ticket = 42; pring_tk[2] = 43;
        if (nvn_repeat_slot_valid(&slot, pring_tk)) { puts("FAIL repeat_slot stale ticket"); bad = 1; }
        /* 4. Reclaim racing between present_now submit and publish: publish must refuse mismatched ticket and clear */
        pring_tk[3] = 99;
        nvn_repeat_slot_reclaim(&slot, 3, pring_tk); /* pring_tk[3] = UINT64_MAX */
        nvn_repeat_slot_publish(&slot, 3, 99, pring_tk, P, crop);
        if (slot.ring != -1 || nvn_repeat_slot_valid(&slot, pring_tk)) { puts("FAIL repeat_slot publish after reclaim"); bad = 1; }
        /* 5. Reclaiming a different ring slot leaves an unrelated valid repeat slot untouched */
        pring_tk[1] = 100; pring_tk[4] = 98;
        nvn_repeat_slot_publish(&slot, 1, 100, pring_tk, P, crop);
        nvn_repeat_slot_reclaim(&slot, 4, pring_tk);
        if (!nvn_repeat_slot_valid(&slot, pring_tk) || slot.ring != 1 || slot.ticket != 100) {
            puts("FAIL repeat_slot unrelated reclaim"); bad = 1;
        }
        puts("repeat_slot reclaim/toggle/publish races: ok");
    }
    return bad;
}
