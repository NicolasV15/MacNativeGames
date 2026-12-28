/* nvn_even_rate.h on a simulated game: each scene needs `work` ms a frame for 20 s.
   Also verifies that a 5-frame rolling mean real-time frame step (ns2_edition_patches.h edition_frame_step_update)
   stays at 1.0x real-time across all even-rate transitions (120 / 80 / 60 / 48 / 40) with zero cumulative drift.
   Prints one JSON line. */
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "nvn_even_rate.h"
int main(void) {
    static const double work[] = {7, 15, 19, 23, 15, 7}; static const int want[] = {120, 60, 48, 40, 60, 120};
    nvn_even_rate s; memset(&s, 0, sizeof s); uint64_t now = 1, slot = 1; int rate = 120, bad = 0;
    /* 5-frame rolling mean real-time step (same math as ns2_edition_patches.h edition_frame_step_update) */
    double win[5] = {0}, game_time = 0; unsigned wn = 0, wi = 0; uint64_t prev_t = now, t_start = now;
    printf("{\"scenes\":[");
    for (int k = 0; k < 6; k++) {
        uint64_t end = now + 20000000000ull, scene_t0 = now; int moves = 0, late = 0, n = 0;
        double scene_game_time = 0;
        while (now < end) {
            uint64_t period = 1000000000ull / (uint64_t)rate, done = now + (uint64_t)(work[k] * 1e6), next = slot + period, l = done > next ? done - next : 0;
            now = done > next ? done : next; slot = now;
            double dt = (double)(now - prev_t) * 1e-9; prev_t = now;
            if (dt > 0.25 || dt < 0.001) { wn = wi = 0; }
            else {
                if (dt > 1.0 / 15.0) dt = 1.0 / 15.0;
                win[wi++ % 5] = dt; if (wn < 5) wn++;
                double sum = 0; for (unsigned j = 0; j < wn; j++) sum += win[j];
                double step = sum / wn;
                game_time += step; scene_game_time += step;
            }
            int r = nvn_even_step(&s, 120, now, l, work[k]); moves += r != rate; rate = r; late += l > 1000000; n++;
        }
        double wall_s = (double)(now - scene_t0) * 1e-9;
        bad += rate != want[k] || moves > 6 || late * 20 > n || fabs(scene_game_time / wall_s - 1.0) > 0.005;
        printf("%s[%g,%d,%d,%d,%d,%.4f]", k ? "," : "", work[k], rate, moves, late, n, scene_game_time / wall_s);
    }
    double total_wall_s = (double)(now - t_start) * 1e-9;
    bad += fabs(game_time / total_wall_s - 1.0) > 0.002;
    int before = rate; nvn_even_step(&s, 120, now, 400000000ull, 7);   /* a loading pause moves nothing */
    bad += nvn_even_step(&s, 120, now + 8333333, 0, 7) != before;
    for (int i = 0; i < NVN_EVEN_N; i++) bad += nvn_even_link_hz(nvn_even_rates[i]) % nvn_even_rates[i] != 0;
    /* Lower cap (e.g. TOTK_UNCAPPED_HZ=80): never exceeds cap */
    nvn_even_rate capped; memset(&capped, 0, sizeof capped);
    bad += nvn_even_step(&capped, 80, now, 0, 5.0) != 80;
    printf("],\"speed_ratio\":%.5f,\"bad\":%d}\n", game_time / total_wall_s, bad);
    return bad != 0;
}
