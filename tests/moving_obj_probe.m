// Deterministic unit probe for totk_moving_cam.inc and totk_moving_obj.inc:
// - partial calloc failure (1st fails, 2nd fails): zero NULL deref, zero leak, camera-only MV stays intact;
// - 3rd-axis orthogonality check (row 1 vs row 2) in mobj_affine;
// - duplicate-match prevention across identical meshes (falls back to camera-only MV when ambiguous);
// - diagnostic log gating (TOTK_MFX_MOVING_LOG) and zero spam on paused/menu frames at frame 1800.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <math.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nvn_obj.h"
#include "nvn_refl.h"
#include "totk_moving.h"

static int g_fail_at = 0, g_alloc_calls = 0, g_alloc_outstanding = 0;
static void *test_calloc(size_t n, size_t sz) {
    g_alloc_calls++;
    if (g_fail_at > 0 && g_alloc_calls == g_fail_at) return NULL;
    void *p = calloc(n, sz);
    if (p) g_alloc_outstanding++;
    return p;
}
static void test_free(void *p) {
    if (p) { g_alloc_outstanding--; free(p); }
}
#define MOBJ_CALLOC test_calloc
#define MOBJ_FREE test_free

static int g_log_count;
#define MLOG(...) do { g_log_count++; } while (0)

@interface NvShader : NSObject { @public nvn_refl rf; } @end
@implementation NvShader @end
@interface NvProg : NSObject { @public NvShader *sh[2]; } @end
@implementation NvProg @end

static struct { p_bind_buf ubo[6][16]; NVNbufferRange vbuf[16]; } S;
static _Atomic uint64_t g_cur_frame = 1;
static int mfx_enabled(void) { return 1; }
static int taa_active(void) { return 0; }
static void pend_materialize(uint64_t addr, uint8_t *dst, size_t n, int flag) {
    (void)flag;
    memcpy(dst, (const void *)(uintptr_t)addr, n);
}

static int g_cam_alt_calls, g_obj_calls, g_last_nobj;
static void mfx_note_camera_alt(const float *cam) { (void)cam; g_cam_alt_calls++; }
static void taa_note_camera_alt(const float *cam) { (void)cam; }
static void mfx_note_objects(const double *step, const int *cam, const double *lo, const double *hi, int n) {
    (void)step; (void)cam; (void)lo; (void)hi;
    g_obj_calls++; g_last_nobj = n;
}
static void taa_note_objects(const double *step, const int *cam, const double *lo, const double *hi, int n) {
    (void)step; (void)cam; (void)lo; (void)hi; (void)n;
}

#include "totk_moving_cam.inc"
#include "totk_moving_obj.inc"

static int g_failures;
static void check(const char *name, int ok, long long v) {
    printf("%s %s %lld\n", name, ok ? "ok" : "FAIL", v);
    g_failures += !ok;
}

static void make_cam(float c[84], float tx) {
    memset(c, 0, 84 * sizeof *c);
    c[0] = 1; c[3] = -tx; c[5] = 1; c[10] = 1;
    c[12] = 1; c[15] = -tx; c[17] = 1; c[22] = -1; c[23] = -0.2f; c[26] = -1;
    c[47] = tx; c[56] = 0.1f; c[57] = 1000.0f; c[62] = 1.0f; c[70] = (float)(M_PI / 2);
}
static void make_mat(float m[12], float x, float y, float z) {
    memset(m, 0, 12 * sizeof *m);
    m[0] = 1; m[3] = x; m[5] = 1; m[7] = y; m[10] = 1; m[11] = z;
}

static void run_gbuf_frame(NvProg *pr, float cam0[84], float cam1[84], float mat[12]) {
    p_draw_idx di = { .prim = 4, .count = 300, .ibuf = 0x1000, .instances = 1 };
    g_mcam_in = 1;
    S.vbuf[0].address = 0x2000;
    S.ubo[0][MFX_CAM_SLOT] = (p_bind_buf){ 0, MFX_CAM_SLOT, (uint64_t)(uintptr_t)cam0, MFX_CAM_SIZE };
    S.ubo[0][1] = (p_bind_buf){ 0, 1, (uint64_t)(uintptr_t)mat, 256 };
    mcam_draw(pr, NULL, &di, 300);
    if (cam1) {
        S.ubo[0][MFX_CAM_SLOT] = (p_bind_buf){ 0, MFX_CAM_SLOT, (uint64_t)(uintptr_t)cam1, MFX_CAM_SIZE };
        mcam_draw(pr, NULL, &di, 600);
    }
    mcam_frame_end();
    atomic_fetch_add(&g_cur_frame, 1);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc < 2) return 2;
        const char *mode = argv[1];

        NvShader *vs = [NvShader new], *fs = [NvShader new];
        vs->rf.nb = 2;
        vs->rf.b[0] = (nvn_rbind){ .kind = NVN_RB_CBUF, .reg = MFX_CAM_SLOT };
        vs->rf.b[1] = (nvn_rbind){ .kind = NVN_RB_CBUF, .reg = 1 };
        NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs;

        float cam0[84], cam1[84], mat[12];
        make_cam(cam0, 0.0f); make_cam(cam1, 5.0f); make_mat(mat, 1.0f, 0.0f, -10.0f);

        if (!strcmp(mode, "alloc_fail_1") || !strcmp(mode, "alloc_fail_2")) {
            g_fail_at = !strcmp(mode, "alloc_fail_1") ? 1 : 2;
            for (int f = 0; f < 3; f++) {
                mat[3] = 1.0f + 0.2f * f;
                run_gbuf_frame(pr, cam0, cam1, mat);
            }
            check("alloc_no_leak", g_alloc_outstanding == 0, g_alloc_outstanding);
            check("alloc_tables_null", g_mobj[0] == NULL && g_mobj[1] == NULL, g_mobj[0] != NULL);
            check("alloc_cam_alt_intact", g_cam_alt_calls == 3, g_cam_alt_calls);
            check("alloc_obj_disabled", g_obj_calls == 0, g_obj_calls);
            return g_failures ? 1 : 0;
        }

        if (!strcmp(mode, "match_and_logs")) {
            // 1. 3rd-axis orthogonality: row0=(1,0,0), row1=(0,1,0), row2=(0,1,0) -> d01=0, d02=0, d12=1 (singular!)
            float bad[12] = { 1, 0, 0, 1,   0, 1, 0, 2,   0, 1, 0, 3 };
            float good[12] = { 1, 0, 0, 1,   0, 1, 0, 2,   0, 0, 1, 3 };
            check("affine_rejects_bad_row12", mobj_affine(bad) == 0, mobj_affine(bad));
            check("affine_accepts_ortho", mobj_affine(good) == 1, mobj_affine(good));

            // 2. Duplicate match prevention (ambiguous): A[0]@0.0 vs B[0]@0.1 and B[1]@0.2 -> both rejected (camera-only MV)
            p_draw_idx di = { .prim = 4, .count = 300, .ibuf = 0x1000, .instances = 1 };
            S.vbuf[0].address = 0x2000;
            S.ubo[0][MFX_CAM_SLOT] = (p_bind_buf){ 0, MFX_CAM_SLOT, (uint64_t)(uintptr_t)cam0, MFX_CAM_SIZE };
            float mA[12], mB0[12], mB1[12];
            make_mat(mA, 0.0f, 0.0f, -10.0f);
            g_mcam_in = 1; S.ubo[0][1] = (p_bind_buf){ 0, 1, (uint64_t)(uintptr_t)mA, 256 };
            mcam_draw(pr, NULL, &di, 300); mcam_frame_end();

            make_mat(mB0, 0.1f, 0.0f, -10.0f); make_mat(mB1, 0.2f, 0.0f, -10.0f);
            g_mcam_in = 1;
            S.ubo[0][1] = (p_bind_buf){ 0, 1, (uint64_t)(uintptr_t)mB0, 256 }; mcam_draw(pr, NULL, &di, 300);
            S.ubo[0][1] = (p_bind_buf){ 0, 1, (uint64_t)(uintptr_t)mB1, 256 }; mcam_draw(pr, NULL, &di, 300);
            mcam_frame_end();
            check("ambiguous_dup_rejected", g_last_nobj == 0, g_last_nobj);

            // 3. One clear match + one farther duplicate: A[0]@0.0 vs B[0]@0.1 and B[1]@0.5 -> only B[0] matches A[0]
            mcam_frame_end();   // menu frame clears previous table cleanly
            g_mobj_st.matched = 0; g_mobj_st.stepped = 0;
            g_mcam_in = 1; S.ubo[0][1] = (p_bind_buf){ 0, 1, (uint64_t)(uintptr_t)mA, 256 };
            mcam_draw(pr, NULL, &di, 300); mcam_frame_end();

            make_mat(mB0, 0.1f, 0.0f, -10.0f); make_mat(mB1, 0.5f, 0.0f, -10.0f);
            g_mcam_in = 1;
            S.ubo[0][1] = (p_bind_buf){ 0, 1, (uint64_t)(uintptr_t)mB0, 256 }; mcam_draw(pr, NULL, &di, 300);
            S.ubo[0][1] = (p_bind_buf){ 0, 1, (uint64_t)(uintptr_t)mB1, 256 }; mcam_draw(pr, NULL, &di, 300);
            mcam_frame_end();
            check("unique_match_only_once", g_last_nobj == 1 && g_mobj_st.matched == 1 && g_mobj_st.stepped == 1, (long long)g_mobj_st.matched);

            // 4. Default logs off across 1800 frames + 10 paused frames
            g_mcam_st.frames = 0; g_mobj_st.frames = 0; g_log_count = 0;
            for (int f = 0; f < 1800; f++) {
                mat[3] = 0.2f * (f % 10);
                run_gbuf_frame(pr, cam0, cam1, mat);
            }
            for (int f = 0; f < 10; f++) mcam_frame_end();   // paused/menu frames at frame 1800
            check("default_logs_silent", g_log_count == 0, g_log_count);
            return g_failures ? 1 : 0;
        }

        if (!strcmp(mode, "logs_enabled")) {
            g_mcam_st.frames = 0; g_mobj_st.frames = 0; g_log_count = 0;
            for (int f = 0; f < 1800; f++) {
                mat[3] = 0.2f * (f % 10);
                run_gbuf_frame(pr, cam0, cam1, mat);
            }
            int at_1800 = g_log_count;
            check("diag_logs_emit", at_1800 > 0, at_1800);
            for (int f = 0; f < 10; f++) mcam_frame_end();   // paused/menu frames at frame 1800
            check("pause_at_1800_no_spam", g_log_count == at_1800, g_log_count - at_1800);
            return g_failures ? 1 : 0;
        }

        return 2;
    }
}
