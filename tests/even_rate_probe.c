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
    /* Regression (#2): caps below 40 (e.g. 30..39 fps) must exit/disable even_rate (return 0), never bump UP to 40 */
    static const int low_caps[] = {0, 24, 30, 35, 39};
    for (unsigned i = 0; i < sizeof low_caps / sizeof *low_caps; i++) {
        bad += nvn_even_top(low_caps[i]) != -1;
        nvn_even_rate lo; memset(&lo, 0, sizeof lo);
        bad += nvn_even_step(&lo, low_caps[i], now, 0, 10.0) != 0;
        /* Transitioning from active 60/40 down to a <40 cap must also disable cleanly */
        bad += nvn_even_step(&lo, 60, now, 0, 10.0) != 60;
        bad += nvn_even_step(&lo, low_caps[i], now + 16666667ull, 0, 10.0) != 0;
    }
    /* Regression (#3): display ceiling lock-in (TOTK_UNCAPPED_HZ=display).
       Physical display max stays 120 Hz even while dynamic link_hz drops to 80 and 48 Hz; stepping down under load
       and then clearing load must step cleanly back up to 120 instead of getting locked at 48/80. */
    nvn_even_rate ceil_s; memset(&ceil_s, 0, sizeof ceil_s);
    const int phys_hz = 120;
    uint64_t t = 1, sl = 1; int cr = 120, saw_48 = 0, saw_80_link = 0, saw_48_link = 0;
    for (int phase = 0; phase < 2; phase++) {
        double w_ms = phase == 0 ? 19.0 : 5.0;   /* heavy (48 fps) then light (120 fps) */
        uint64_t pend = t + (phase == 0 ? 5000000000ull : 40000000000ull);
        while (t < pend) {
            uint64_t per = 1000000000ull / (uint64_t)cr, dn = t + (uint64_t)(w_ms * 1e6), nx = sl + per;
            uint64_t l = dn > nx ? dn - nx : 0; t = dn > nx ? dn : nx; sl = t;
            int link_hz = nvn_even_link_hz(cr);
            if (link_hz == 80) saw_80_link = 1;
            if (link_hz == 48) saw_48_link = 1;
            /* Physical display ceiling (not dynamic link_hz) feeds cap */
            cr = nvn_even_step(&ceil_s, phys_hz, t, l, w_ms);
            if (cr == 48) saw_48 = 1;
        }
    }
    bad += !saw_48 || !saw_48_link || !saw_80_link || cr != 120;
    printf("],\"speed_ratio\":%.5f,\"bad\":%d}\n", game_time / total_wall_s, bad);
    return bad != 0;
}
