/* nvn_even_rate.h on a simulated game: each scene needs `work` ms a frame for 20 s.
   Also verifies that a 5-frame rolling mean real-time frame step (ns2_edition_patches.h edition_frame_step_update,
   used by GAME_BOTW2 bw2_patch_realtime) stays at 1.0x real-time across all even-rate transitions (120 / 80 / 60 / 48 / 40)
   with zero cumulative drift, plus R3 #5 user caps (30/39/40), display cap recovery without self-feedback, and
   TOTK_BENCH_FRAMES isolation. Prints one JSON line. */
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "nvn_even_rate.h"
#include "nvn_present_repeat.h"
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
    /* Frames that take too long without ever being counted late: 25 ms at 80, then 14.7 (seen in the game). Down within a second; five hitches in ten seconds move nothing. */
    static const double blind[] = {25, 14.7};
    for (int k = 0; k < 2; k++) {
        nvn_even_rate b; memset(&b, 0, sizeof b); uint64_t t = 1; nvn_even_step(&b, 80, t, 0, 7); int n = 0;
        while (n < 200 && nvn_even_rates[b.at] == 80) { t += (uint64_t)(blind[k] * 1e6); nvn_even_step(&b, 80, t, 0, 7); n++; }
        bad += n > 70 || nvn_even_rates[b.at] != 60; printf("%s[%d]", k ? "," : "],\"blind\":[", n);
        memset(&b, 0, sizeof b); t = 1; nvn_even_step(&b, 80, t, 0, 7);
        for (int i = 1; i < 800; i++) { t += i % 160 ? 12500000 : 60000000; nvn_even_step(&b, 80, t, i % 160 ? 0 : 47500000, 7); }
        bad += nvn_even_rates[b.at] != 80;
    }
    int before = rate; nvn_even_step(&s, 120, now, 400000000ull, 7);   /* a loading pause moves nothing */
    bad += nvn_even_step(&s, 120, now + 8333333, 0, 7) != before;
    for (int i = 0; i < NVN_EVEN_N; i++) bad += nvn_even_link_hz(nvn_even_rates[i]) % nvn_even_rates[i] != 0;
    /* R3 #5: user caps 30 and 39 (< NVN_EVEN_MIN) bypass even-rate (return 0); cap 40 holds 40. */
    {
        nvn_even_rate c; memset(&c, 0, sizeof c);
        bad += nvn_even_step(&c, 30, 1000000000ull, 0, 5.0) != 0;
        bad += nvn_even_step(&c, 39, 1033333333ull, 0, 5.0) != 0;
        bad += nvn_even_step(&c, 40, 1066666666ull, 0, 5.0) != 40;
        bad += nvn_even_step(&c, 35, 1100000000ull, 0, 5.0) != 0;
        bad += nvn_even_step(&c, 80, 1133333333ull, 0, 5.0) != 80;
    }
    /* R3 #5 (R2): TOTK_UNCAPPED_HZ=display uses physical_hz from the packed display snapshot even when display_hz == 0,
       never falling back to requested link_hz (80/48), so dropping 120 -> 80 or 48 recovers back to 120. */
    {
        uint64_t packed = nvn_display_snap_pack(0, 120, 1, 1, 1, 7);
        nvn_display_snap snap = nvn_display_snap_unpack(packed);
        const int phys_hz = nvn_display_snap_physical_hz(snap);
        bad += phys_hz != 120;
        static const double dwork[] = {7, 11.2, 19.0, 7};
        static const int dwant[] = {120, 80, 48, 120};
        nvn_even_rate d; memset(&d, 0, sizeof d);
        uint64_t dt = 1, dslot = 1; int drate = 120, saw_80_link = 0, saw_48_link = 0;
        for (int k = 0; k < 4; k++) {
            uint64_t end = dt + (k == 3 ? 60000000000ull : 20000000000ull);
            while (dt < end) {
                uint64_t period = 1000000000ull / (uint64_t)drate;
                uint64_t done = dt + (uint64_t)(dwork[k] * 1e6), next = dslot + period;
                uint64_t l = done > next ? done - next : 0;
                dt = done > next ? done : next; dslot = dt;
                /* Cap is derived from physical display Hz (phys_hz), independent of nvn_even_link_hz(drate) */
                int link_hz = nvn_even_link_hz(drate);
                if (link_hz == 80) saw_80_link = 1;
                if (link_hz == 48) saw_48_link = 1;
                drate = nvn_even_step(&d, phys_hz, dt, l, dwork[k]);
            }
            bad += drate != dwant[k];
        }
        bad += !saw_80_link || !saw_48_link;
    }
    /* P2: TOTK_BENCH_FRAMES isolation semantics (empty string, active bench, runtime flag override blocked without env opt-in) */
    bad += nvn_bench_frames_active(NULL) != 0;
    bad += nvn_bench_frames_active("") != 0;
    bad += nvn_bench_frames_active("/tmp/bench.txt") != 1;
    bad += nvn_policy_enabled(NULL, 1, "") != 1;
    bad += nvn_policy_enabled(NULL, 1, "/tmp/bench.txt") != 0;
    bad += nvn_policy_enabled("1", 1, "/tmp/bench.txt") != 1;
    bad += nvn_policy_enabled("0", 1, "") != 0;
    bad += nvn_policy_enabled("1", 0, "/tmp/bench.txt") != 1;
    bad += nvn_policy_active(1, NULL, 1, "/tmp/bench.txt") != 0;
    bad += nvn_policy_active(1, "0", 1, "/tmp/bench.txt") != 0;
    bad += nvn_policy_active(1, "1", 0, "/tmp/bench.txt") != 1;
    bad += nvn_policy_active(0, "1", 1, "/tmp/bench.txt") != 0;
    bad += nvn_policy_active(1, NULL, 0, "") != 1;
    bad += nvn_policy_active(0, NULL, 1, "") != 0;
    printf("],\"speed_ratio\":%.5f,\"bad\":%d}\n", game_time / total_wall_s, bad);
    return bad != 0;
}
