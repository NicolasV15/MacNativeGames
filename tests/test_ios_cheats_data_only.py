"""Verification of iOS Data-Only safe mode Cheat VM (games/totk/runtime/cheats.c and loader.c)
for TotK 1.4.3, TotK NS2 (tk2), BotW 1.9.0, and BotW NS2 (bw2).

Verifies:
1. iOS W^X R-X redline: compiling cheats.c for iphoneos arm64 produces zero references to
   mach_vm_remap / vm_remap / mach_vm_protect / mach_vm_deallocate / sys_icache_invalidate,
   omits runtime_cheats_snapshot / runtime_cheats_patched, and passes -Wall -Wextra -Werror
   across all 4 Zelda builds (plus macosx arm64 and loader.c cross-SDK syntax checks).
2. loader.c starts runtime_cheats_start() on iOS Zelda builds after seal/modules_ready without
   calling runtime_cheats_snapshot/patched.
3. End-to-end native execution in simulated TARGET_OS_IPHONE=1 mode with real PROT_READ|PROT_EXEC
   code and PROT_READ rodata mappings:
   - read_build_id() fallback without extracted/<ver>/exefs/main.build-id and TOTK_GAME_DATA fallback
   - find_data_dir() from TOTK_PROFILE_DIR=<Documents>/save (with/without trailing slash)
   - built-in cheats_mng.h classification (data cheats usable; code-writing cheats CHEAT_REFUSED)
   - Documents/cheats/<bid>.txt loading, static & dynamic code-write refusal without touching RX pages
   - guarded data/heap reads & writes respecting game_ready() and surviving bad pointers safely
   - auto-backup Documents/save -> Documents/save-before-cheats once on first enable (respecting save_busy)
   - runtime_cheats_reload() and .enabled persistence even when Documents/cheats did not pre-exist.
"""
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'games/totk/runtime'
GFX_INC = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn/include'
CHEATS_C = RUNTIME / 'cheats.c'
LOADER_C = RUNTIME / 'loader.c'
CHEAT_VM_C = RUNTIME / 'cheat_vm.c'

ZELDA_BUILDS = (
    ('totk143', ('-DTOTK_GAME_V143=1',), '277178B7DBA1B6D4', 23, 2),
    ('tk2', ('-DGAME_TOTK2=1', '-DGAME_NS2=1'), '6FC84352F8FF2990', 23, 2),
    ('botw190', ('-DGAME_BOTW=1', '-DGAME_BOTW190=1'), 'CD57B23FA4BBAD65', 0, 4),
    ('bw2', ('-DGAME_BOTW2=1', '-DGAME_NS2=1'), '417ADA05F4C747CD', 0, 1),
)

IOS_EMBED_STUB = """\
#pragma once
#include <stdint.h>
typedef struct { const char *name, *x0, *w, *x1, *x0alt; } IosEmbed;
static const IosEmbed ios_embed[] = {{"main", "", "", "", ""}};
"""


def has_sdk(sdk):
    if sys.platform != 'darwin' or not shutil.which('xcrun'):
        return False
    p = subprocess.run(['xcrun', '--sdk', sdk, '--show-sdk-path'], capture_output=True, text=True)
    return p.returncode == 0 and bool(p.stdout.strip())


class IosCheatsStaticAndLoaderChecks(unittest.TestCase):
    def test_loader_starts_cheats_after_seal_without_snapshot_on_ios(self):
        loader = LOADER_C.read_text()
        snap_guard = '#if (defined(GAME_TOTK) || defined(GAME_BOTW) || defined(GAME_TOTK2) || defined(GAME_BOTW2)) && !TARGET_OS_IPHONE'
        start_guard = '#if defined(GAME_TOTK) || defined(GAME_BOTW) || defined(GAME_TOTK2) || defined(GAME_BOTW2)'
        self.assertEqual(loader.count(snap_guard), 1)
        self.assertIn('runtime_cheats_snapshot(&modules[i])', loader[loader.index(snap_guard):loader.index('#else', loader.index(snap_guard))])
        self.assertIn('runtime_cheats_patched(&modules[i])', loader[loader.index(snap_guard):loader.index('#else', loader.index(snap_guard))])
        seal_pos = loader.index('for(unsigned i=0;i<NM;i++){seal(&modules[i]);check_permissions(&modules[i]);}')
        ready_pos = loader.index('__atomic_store_n(&modules_ready,1,__ATOMIC_RELEASE);')
        start_pos = loader.index(start_guard + '\n if(!strcmp(argv[2],"boot"))runtime_cheats_start();')
        self.assertLess(seal_pos, ready_pos)
        self.assertLess(ready_pos, start_pos)
        self.assertIn('const Module *runtime_main_module(void)', loader)


@unittest.skipUnless(has_sdk('iphoneos') and has_sdk('macosx'), 'requires Xcode iphoneos and macosx SDKs')
class IosCheatsCrossSdkAndSymbolAudit(unittest.TestCase):
    def test_iphoneos_and_macosx_strict_compile_and_zero_remap_symbols(self):
        forbidden_undef = {
            '_mach_vm_remap',
            '_vm_remap',
            '_mach_vm_protect',
            '_mach_vm_deallocate',
            '_sys_icache_invalidate',
        }
        required_exports = {
            '_runtime_cheats_start',
            '_runtime_cheats_ready',
            '_runtime_cheats_code_ok',
            '_runtime_cheats_count',
            '_runtime_cheats_name',
            '_runtime_cheats_name_zh',
            '_runtime_cheats_state',
            '_runtime_cheats_problem',
            '_runtime_cheats_set',
            '_runtime_cheats_reload',
            '_runtime_cheats_path',
            '_runtime_cheats_dir',
            '_runtime_cheats_build_id',
        }
        with tempfile.TemporaryDirectory(prefix='ios-cheats-sdk-') as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / 'ios_embed.h').write_text(IOS_EMBED_STUB)

            for name, defs, _, _, _ in ZELDA_BUILDS:
                with self.subTest(build=name):
                    # 1. iphoneos arm64 compile of cheats.c + nm symbol audit
                    ios_obj = tmp_dir / f'cheats_{name}_ios.o'
                    cmd_ios_cheats = [
                        'xcrun', '--sdk', 'iphoneos', 'clang', '-arch', 'arm64', '-std=c11', '-O2',
                        '-Wall', '-Wextra', '-Werror', '-DGAME_TOTK_RT=1', *defs,
                        '-I', str(RUNTIME), '-I', str(GFX_INC),
                        '-c', str(CHEATS_C), '-o', str(ios_obj),
                    ]
                    p = subprocess.run(cmd_ios_cheats, capture_output=True, text=True, timeout=60)
                    self.assertEqual(p.returncode, 0, f'{name} iphoneos cheats.c:\n{p.stdout}{p.stderr}')

                    nm_u = subprocess.run(['xcrun', 'nm', '-u', str(ios_obj)], capture_output=True, text=True, check=True)
                    undefs = {line.strip() for line in nm_u.stdout.splitlines() if line.strip()}
                    self.assertEqual(undefs & forbidden_undef, set(), f'{name} iphoneos cheats.o imported forbidden VM symbols: {undefs & forbidden_undef}')

                    nm_g = subprocess.run(['xcrun', 'nm', '-g', '--defined-only', str(ios_obj)], capture_output=True, text=True, check=True)
                    defined = {line.split()[-1] for line in nm_g.stdout.splitlines() if line.strip()}
                    self.assertTrue(required_exports.issubset(defined), f'{name} missing exports: {required_exports - defined}')
                    self.assertNotIn('_runtime_cheats_snapshot', defined)
                    self.assertNotIn('_runtime_cheats_patched', defined)

                    # 2. macosx arm64 compile of cheats.c
                    mac_obj = tmp_dir / f'cheats_{name}_mac.o'
                    cmd_mac_cheats = [
                        'xcrun', '--sdk', 'macosx', 'clang', '-arch', 'arm64', '-std=c11', '-O2',
                        '-Wall', '-Wextra', '-Werror', '-DGAME_TOTK_RT=1', *defs,
                        '-I', str(RUNTIME), '-I', str(GFX_INC),
                        '-c', str(CHEATS_C), '-o', str(mac_obj),
                    ]
                    p = subprocess.run(cmd_mac_cheats, capture_output=True, text=True, timeout=60)
                    self.assertEqual(p.returncode, 0, f'{name} macosx cheats.c:\n{p.stdout}{p.stderr}')

                    # 3. iphoneos arm64 syntax check of loader.c
                    cmd_ios_loader = [
                        'xcrun', '--sdk', 'iphoneos', 'clang', '-arch', 'arm64', '-std=c11', '-O2',
                        '-Wall', '-Wextra', '-Werror', '-Dmain=totk_host_main', '-DGAME_TOTK_RT=1', *defs,
                        '-I', str(RUNTIME), '-I', str(GFX_INC), '-I', str(tmp_dir),
                        '-fsyntax-only', str(LOADER_C),
                    ]
                    p = subprocess.run(cmd_ios_loader, capture_output=True, text=True, timeout=60)
                    self.assertEqual(p.returncode, 0, f'{name} iphoneos loader.c:\n{p.stdout}{p.stderr}')

                    # 4. macosx arm64 syntax check of loader.c
                    cmd_mac_loader = [
                        'xcrun', '--sdk', 'macosx', 'clang', '-arch', 'arm64', '-std=c11', '-O2',
                        '-Wall', '-Wextra', '-Werror', '-DGAME_TOTK_RT=1', *defs,
                        '-I', str(RUNTIME), '-I', str(GFX_INC),
                        '-fsyntax-only', str(LOADER_C),
                    ]
                    p = subprocess.run(cmd_mac_loader, capture_output=True, text=True, timeout=60)
                    self.assertEqual(p.returncode, 0, f'{name} macosx loader.c:\n{p.stdout}{p.stderr}')

            # Non-Zelda NS2 build (DKB) also compiles cheats.c cleanly on iphoneos
            dkb_obj = tmp_dir / 'cheats_dkb_ios.o'
            p = subprocess.run([
                'xcrun', '--sdk', 'iphoneos', 'clang', '-arch', 'arm64', '-std=c11', '-O2',
                '-Wall', '-Wextra', '-Werror', '-DGAME_TOTK_RT=1', '-DGAME_DKB=1', '-DGAME_NS2=1',
                '-I', str(RUNTIME), '-I', str(GFX_INC),
                '-c', str(CHEATS_C), '-o', str(dkb_obj),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, f'dkb iphoneos cheats.c:\n{p.stdout}{p.stderr}')


@unittest.skipUnless(sys.platform == 'darwin' and platform.machine() == 'arm64' and shutil.which('xcrun'),
                     'native Apple Silicon execution probe requires macOS arm64 + Xcode clang')
class IosCheatsDataOnlyNativeProbe(unittest.TestCase):
    HARNESS_SRC = r'''
#include <TargetConditionals.h>
#undef TARGET_OS_IPHONE
#define TARGET_OS_IPHONE 1
#include "cheats.c"
#include <sys/mman.h>

static uint32_t g_heap[64];
static uint64_t g_world_frame, g_frames;
static int g_save_busy;
static Module g_main_mod;

const Module *runtime_main_module(void) { return &g_main_mod; }
void runtime_guest_regions(uint64_t base[3], uint64_t size[3]) {
    for (int i = 0; i < 3; i++) base[i] = size[i] = 0;
    base[0] = (uintptr_t)g_heap; size[0] = sizeof g_heap;
}
uint64_t mtl_world_frame(void) { return g_world_frame; }
uint64_t dm_nvn_frame_count(void) { return g_frames; }
uint64_t runtime_input_buttons(void) { return 0; }
int runtime_fs_save_busy(void) { return g_save_busy; }

static int checks, failures;
#define CHECK(cond, ...) do { checks++; if (!(cond)) { failures++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

enum {
    TEXT_END = 0x02C00000,   /* 44 MiB RX code (covers all 4 builds' code write offsets) */
    RO_END   = 0x03000000,   /* 4 MiB R-- rodata */
    DATA_OFF = 0x03000000,   /* 16 MiB RW data/bss [0x03000000, 0x04000000) */
    IMAGE    = 0x04000000,
    MAP_SIZE = 0x04004000,
    GUARD_SZ = 0x00008000,
};

static void write_file(const char *path, const char *text) {
    FILE *f = fopen(path, "wb");
    if (!f || fwrite(text, 1, strlen(text), f) != strlen(text) || fclose(f)) {
        fprintf(stderr, "cannot write %s\n", path);
        exit(2);
    }
}

static int file_exists(const char *path) {
    struct stat st;
    return stat(path, &st) == 0;
}

static int find_cheat(const char *name) {
    for (int i = 0; i < runtime_cheats_count(); i++)
        if (!strcmp(runtime_cheats_name(i), name)) return i;
    return -1;
}

static void tick_once(void) {
    pthread_mutex_lock(&mu);
    run_all();
    pthread_mutex_unlock(&mu);
}

int main(int argc, char **argv) {
    if (argc != 5) return 2;
    const char *work = argv[1];
    const char *want_bid = argv[2];
    const int want_builtin_usable = atoi(argv[3]);
    const int want_builtin_refused = atoi(argv[4]);
    if (chdir(work) != 0) return 3;

    /* 1. Prepare Documents/save (NO extracted/ folder and NO Documents/cheats folder yet!). */
    char docs[1024], save_dir[1100], save_sub[1120], save_file[1150], backup_file[1150];
    snprintf(docs, sizeof docs, "%s/Documents", work);
    snprintf(save_dir, sizeof save_dir, "%s/save", docs);
    snprintf(save_sub, sizeof save_sub, "%s/slot0", save_dir);
    snprintf(save_file, sizeof save_file, "%s/progress.sav", save_sub);
    snprintf(backup_file, sizeof backup_file, "%s/save-before-cheats/slot0/progress.sav", docs);
    mkdir(docs, 0755);
    mkdir(save_dir, 0755);
    mkdir(save_sub, 0755);
    write_file(save_file, "ORIG-SAVE-V1");

    /* Include trailing slash on TOTK_PROFILE_DIR to exercise normalization in find_data_dir() & backup_profile(). */
    char profile_env[1120];
    snprintf(profile_env, sizeof profile_env, "%s/", save_dir);
    setenv("TOTK_PROFILE_DIR", profile_env, 1);
    unsetenv("TOTK_GAME_DATA");

    /* 2. Map synthetic main with REAL RX code + RO rodata + RW data/bss! */
    uint8_t *mem = mmap(NULL, MAP_SIZE, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(mem != MAP_FAILED, "mmap failed");
    uint8_t orig_text[GUARD_SZ], orig_ro[GUARD_SZ];
    for (unsigned off = 0; off < GUARD_SZ; off += 4) {
        uint32_t nop = 0xd503201fu;
        memcpy(mem + off, &nop, 4);
    }
    for (unsigned off = 0; off < GUARD_SZ; off += 4) {
        uint32_t tag = 0x524f0000u | (off & 0xffffu);
        memcpy(mem + TEXT_END + off, &tag, 4);
    }
    memcpy(orig_text, mem, GUARD_SZ);
    memcpy(orig_ro, mem + TEXT_END, GUARD_SZ);

    /* Put pointers inside RW data:
       +0x03008800 -> &g_heap[4] (valid heap pointer)
       +0x03008808 -> 0xdeadbeef0000ULL (unmapped bad pointer)
       +0x03008810 -> mem + 0x100 (points into sealed RX code page!) */
    uint64_t p_heap = (uintptr_t)&g_heap[4];
    uint64_t p_bad  = 0x0000deadbeef0000ull;
    uint64_t p_rx   = (uintptr_t)(mem + 0x100);
    memcpy(mem + DATA_OFF + 0x8800, &p_heap, 8);
    memcpy(mem + DATA_OFF + 0x8808, &p_bad, 8);
    memcpy(mem + DATA_OFF + 0x8810, &p_rx, 8);

    /* Seal code R-X and rodata R-- exactly like iOS loader.c! */
    CHECK(mprotect(mem, TEXT_END, PROT_READ | PROT_EXEC) == 0, "mprotect RX");
    CHECK(mprotect(mem + TEXT_END, RO_END - TEXT_END, PROT_READ) == 0, "mprotect RO");

    g_main_mod = (Module){
        .name = "main", .digest = "0000000000000000000000000000000000000000000000000000000000000000",
        .file_size = MAP_SIZE, .size = MAP_SIZE,
        .text_end = TEXT_END, .ro_off = TEXT_END, .data_off = DATA_OFF,
        .patch_off = IMAGE, .key_off = IMAGE, .base = mem,
    };

    /* 3. Start iOS data-only engine (NO runtime_cheats_snapshot / patched!). */
    runtime_cheats_start();
    CHECK(runtime_cheats_ready() == 1, "ready should be 1");
    CHECK(runtime_cheats_code_ok() == 0, "code_ok must be 0 on iOS");
    CHECK(!strcmp(runtime_cheats_build_id(), want_bid), "bid got %s want %s", runtime_cheats_build_id(), want_bid);

    char cdir[1100], ctxt[1100], cenabled[1100];
    CHECK(runtime_cheats_dir(cdir, sizeof cdir) == 1, "cheats_dir");
    char want_dir[1100];
    snprintf(want_dir, sizeof want_dir, "%s/cheats", docs);
    CHECK(!strcmp(cdir, want_dir), "cheats_dir got %s want %s", cdir, want_dir);
    CHECK(runtime_cheats_path(ctxt, sizeof ctxt, ".txt") == 1, "cheats_path .txt");
    CHECK(runtime_cheats_path(cenabled, sizeof cenabled, ".enabled") == 1, "cheats_path .enabled");

    /* Verify built-in cheats_mng.h counts: usable vs refused. */
    int builtin_usable = 0, builtin_refused = 0, first_usable = -1;
    for (int i = 0; i < runtime_cheats_count(); i++) {
        int st = runtime_cheats_state(i);
        if (st & CHEAT_TITLE) continue;
        if (st & CHEAT_REFUSED) {
            builtin_refused++;
            char why[PROBLEM] = "";
            runtime_cheats_problem(i, why, sizeof why);
            CHECK(strstr(why, "iOS") != NULL && strstr(why, "Mac") != NULL,
                  "builtin refused reason unclear for %s: %s", runtime_cheats_name(i), why);
        } else {
            builtin_usable++;
            if (first_usable < 0) first_usable = i;
        }
    }
    CHECK(builtin_usable == want_builtin_usable, "builtin usable got %d want %d", builtin_usable, want_builtin_usable);
    CHECK(builtin_refused == want_builtin_refused, "builtin refused got %d want %d", builtin_refused, want_builtin_refused);

    /* When built-in data cheats exist, enabling while save is busy is rejected, and enabling when idle
       auto-creates Documents/cheats/<bid>.enabled AND copies Documents/save -> Documents/save-before-cheats! */
    int backed_up_already = 0;
    if (first_usable >= 0) {
        CHECK(!file_exists(cdir), "cheats dir should not exist yet");
        CHECK(!file_exists(backup_file), "backup must not exist before first enable");
        g_save_busy = 1;
        CHECK(!(runtime_cheats_set(first_usable, 1) & CHEAT_ON), "must not enable builtin while save is busy");
        CHECK(!file_exists(backup_file), "backup must not be created while save is busy");
        g_save_busy = 0;
        CHECK(runtime_cheats_set(first_usable, 1) & CHEAT_ON, "builtin usable cheat should enable");
        CHECK(file_exists(backup_file), "backup must be created on first builtin enable");
        CHECK(file_exists(cenabled), ".enabled must be auto-created even without pre-existing cheats dir");
        CHECK(!(runtime_cheats_set(first_usable, 0) & CHEAT_ON), "builtin usable cheat should disable");
        backed_up_already = 1;
    }

    /* 4. Write Documents/cheats/<bid>.txt with mixed data/heap/code/master/dynamic-RX cheats and reload! */
    mkdir(cdir, 0755);
    const char *user_txt =
        "{Master Code Write Refused}\n"
        "04000000 00000040 D503201F\n\n"
        "[Static Code Write]\n"
        "04000000 00000100 52800020\n\n"
        "[Static Rodata Write]\n"
        "04000000 02C04010 11223344\n\n"
        "[Static TypeA Code Write]\n"
        "40010000 00000000 52800020\n"
        "A4100400 00000120\n\n"
        "[Out Of Main Write]\n"
        "04000000 04000000 00000001\n\n"
        "[Dynamic RX Write]\n"
        "580F0000 03008810\n"
        "640F0000 00000000 52800020\n\n"
        "[Writable Data Write]\n"
        "04000000 03009000 12345678\n\n"
        "[Heap Pointer Write]\n"
        "580F0000 03008800\n"
        "640F0000 00000000 000F423F\n\n"
        "[Bad Pointer Safe]\n"
        "580F0000 03008808\n"
        "640F0000 00000000 00000007\n\n";
    write_file(ctxt, user_txt);
    CHECK(runtime_cheats_reload() == 1, "reload should return 1");

    int idx_master = find_cheat("Master Code Write Refused");
    int idx_code   = find_cheat("Static Code Write");
    int idx_ro     = find_cheat("Static Rodata Write");
    int idx_typea  = find_cheat("Static TypeA Code Write");
    int idx_oob    = find_cheat("Out Of Main Write");
    int idx_dynrx  = find_cheat("Dynamic RX Write");
    int idx_data   = find_cheat("Writable Data Write");
    int idx_heap   = find_cheat("Heap Pointer Write");
    int idx_badptr = find_cheat("Bad Pointer Safe");
    CHECK(idx_master >= 0 && idx_code >= 0 && idx_ro >= 0 && idx_typea >= 0 &&
          idx_oob >= 0 && idx_dynrx >= 0 && idx_data >= 0 && idx_heap >= 0 && idx_badptr >= 0,
          "all user cheats parsed");

    /* Static code/RO/TypeA/OOB cheats must be refused at classify() time and stay off. */
    int refused_ids[5] = {idx_master, idx_code, idx_ro, idx_typea, idx_oob};
    for (int i = 0; i < 5; i++) {
        int id = refused_ids[i];
        int st = runtime_cheats_state(id);
        CHECK((st & CHEAT_REFUSED) && !(st & CHEAT_ON), "cheat %s should be REFUSED (st=%#x)", runtime_cheats_name(id), st);
        char why[PROBLEM] = "";
        runtime_cheats_problem(id, why, sizeof why);
        CHECK(why[0] != 0, "cheat %s missing reason", runtime_cheats_name(id));
        if (id != idx_oob) {
            CHECK((st & CHEAT_CODE) != 0, "cheat %s should have CHEAT_CODE", runtime_cheats_name(id));
            CHECK(strstr(why, "iOS") != NULL && strstr(why, "Mac") != NULL, "cheat %s reason: %s", runtime_cheats_name(id), why);
        }
        int after = runtime_cheats_set(id, 1);
        CHECK(!(after & CHEAT_ON), "refused cheat %s must not enable", runtime_cheats_name(id));
    }

    /* 5. Auto-backup save -> save-before-cheats on first enable, respecting runtime_fs_save_busy(). */
    if (!backed_up_already) {
        CHECK(!file_exists(backup_file), "backup must not exist before first enable");
        g_save_busy = 1;
        int busy_st = runtime_cheats_set(idx_data, 1);
        CHECK(!(busy_st & CHEAT_ON), "must not enable while save is busy");
        CHECK(!file_exists(backup_file), "backup must not be created while save is busy");
        g_save_busy = 0;
    }
    int data_st = runtime_cheats_set(idx_data, 1);
    CHECK((data_st & CHEAT_ON) && !(data_st & CHEAT_REFUSED), "Writable Data Write should enable");
    CHECK(file_exists(backup_file), "save-before-cheats backup must be created on first enable");
    CHECK(file_exists(cenabled), ".enabled file must be created");

    /* Modify live save, then enable a second cheat: backup must NOT be overwritten! */
    write_file(save_file, "MODIFIED-SAVE-V2");
    CHECK(runtime_cheats_set(idx_heap, 1) & CHEAT_ON, "Heap Pointer Write should enable");
    CHECK(runtime_cheats_set(idx_badptr, 1) & CHEAT_ON, "Bad Pointer Safe should enable");
    CHECK(runtime_cheats_set(idx_dynrx, 1) & CHEAT_ON, "Dynamic RX Write starts ON before runtime intercept");
    FILE *bf = fopen(backup_file, "rb");
    char bbuf[64] = "";
    if (bf) { size_t n = fread(bbuf, 1, sizeof bbuf - 1, bf); bbuf[n] = 0; fclose(bf); }
    CHECK(!strcmp(bbuf, "ORIG-SAVE-V1"), "backup overwritten: got '%s'", bbuf);

    /* 6. Tick BEFORE world_frame / HEAP_FRAMES:
       - Writable Data Write succeeds (in main RW data)
       - Heap Pointer Write is deferred (game_ready() == 0)
       - Bad Pointer Safe does not crash
       - Dynamic RX Write is intercepted by ro_write(), switched OFF, marked CHEAT_REFUSED permanently, RX untouched! */
    tick_once();
    uint32_t data_val = 0;
    memcpy(&data_val, mem + DATA_OFF + 0x9000, 4);
    CHECK(data_val == 0x12345678u, "data write got %#x", data_val);
    CHECK(g_heap[4] == 0u, "heap must not be written before game_ready (got %u)", g_heap[4]);
    int dyn_st = runtime_cheats_state(idx_dynrx);
    CHECK((dyn_st & CHEAT_REFUSED) && !(dyn_st & CHEAT_ON), "Dynamic RX Write must be refused at runtime (st=%#x)", dyn_st);
    char dyn_why[PROBLEM] = "";
    runtime_cheats_problem(idx_dynrx, dyn_why, sizeof dyn_why);
    CHECK(strstr(dyn_why, "iOS") != NULL && strstr(dyn_why, "Mac") != NULL, "Dynamic RX reason: %s", dyn_why);

    /* 7. Enter world -> Heap Pointer Write writes 999999 to g_heap[4], other heap words untouched! */
    g_frames = 100;
    g_world_frame = 100;
    tick_once();
    CHECK(g_heap[4] == 999999u, "heap write in world got %u", g_heap[4]);
    for (int i = 0; i < 64; i++) CHECK(i == 4 || g_heap[i] == 0u, "heap[%d] corrupted: %u", i, g_heap[i]);

    /* 8. Verify guarded RX code + RO rodata pages remained 100% byte-for-byte unchanged! */
    CHECK(memcmp(mem, orig_text, GUARD_SZ) == 0, "RX code pages were modified!");
    CHECK(memcmp(mem + TEXT_END, orig_ro, GUARD_SZ) == 0, "RO rodata pages were modified!");

    /* 9. Verify TOTK_GAME_DATA/main.build-id fallback/override works on iOS! */
    char gd[1024], gd_bid[1100];
    snprintf(gd, sizeof gd, "%s/game-data", work);
    mkdir(gd, 0755);
    snprintf(gd_bid, sizeof gd_bid, "%s/main.build-id", gd);
    write_file(gd_bid, "aabbccdd11223344556677889900aabbccddeeff\n");
    setenv("TOTK_GAME_DATA", gd, 1);
    build_id[0] = 0;
    CHECK(read_build_id() == 1 && !strcmp(build_id, "AABBCCDD11223344"), "TOTK_GAME_DATA bid got %s", build_id);

    munmap(mem, MAP_SIZE);
    printf("{\"probe\":\"ios-cheats-data-only\",\"bid\":\"%s\",\"checks\":%d,\"failures\":%d}\n", want_bid, checks, failures);
    return failures ? 1 : 0;
}
'''

    def test_all_four_zelda_builds_data_only_runtime(self):
        with tempfile.TemporaryDirectory(prefix='ios-cheats-native-') as tmp:
            tmp_dir = Path(tmp)
            harness = tmp_dir / 'ios_cheats_probe.c'
            harness.write_text(self.HARNESS_SRC)
            for name, defs, bid, want_usable, want_refused in ZELDA_BUILDS:
                with self.subTest(build=name):
                    exe = tmp_dir / f'probe_{name}'
                    build = subprocess.run(
                        ['xcrun', 'clang', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
                         '-Wno-unused-function', '-DGAME_TOTK_RT=1', *defs,
                         '-I', str(RUNTIME), str(harness), str(CHEAT_VM_C), '-o', str(exe)],
                        capture_output=True, text=True, timeout=60,
                    )
                    self.assertEqual(build.returncode, 0, f'{name} build failed:\n{build.stdout}{build.stderr}')
                    work = tmp_dir / f'work_{name}'
                    work.mkdir()
                    run = subprocess.run(
                        [str(exe), str(work), bid, str(want_usable), str(want_refused)],
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(run.returncode, 0, f'{name} run failed:\n{run.stdout}{run.stderr}')
                    self.assertIn(f'"bid":"{bid}"', run.stdout)
                    self.assertIn('"failures":0}', run.stdout)

    RUN_ALL_BACKUP_HARNESS = r'''
#include <TargetConditionals.h>
#undef TARGET_OS_IPHONE
#define TARGET_OS_IPHONE 1
#include "cheats.c"
#include <sys/mman.h>

static uint32_t g_heap[16];
static int g_save_busy;
static Module g_main_mod;

const Module *runtime_main_module(void) { return &g_main_mod; }
void runtime_guest_regions(uint64_t base[3], uint64_t size[3]) {
    for (int i = 0; i < 3; i++) base[i] = size[i] = 0;
    base[0] = (uintptr_t)g_heap; size[0] = sizeof g_heap;
}
uint64_t mtl_world_frame(void) { return 100; }
uint64_t dm_nvn_frame_count(void) { return 100; }
uint64_t runtime_input_buttons(void) { return 0; }
int runtime_fs_save_busy(void) { return g_save_busy; }

static int checks, failures;
#define CHECK(cond, ...) do { checks++; if (!(cond)) { failures++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

enum {
    DATA_OFF = 0x03000000,
    IMAGE    = 0x04000000,
    MAP_SIZE = 0x04004000,
};

static void write_file(const char *path, const char *text) {
    FILE *f = fopen(path, "wb");
    if (!f || fwrite(text, 1, strlen(text), f) != strlen(text) || fclose(f)) exit(2);
}

static int file_exists(const char *path) {
    struct stat st;
    return stat(path, &st) == 0;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    const char *work = argv[1];
    const char *mode = argv[2]; /* "enabled" or "master" */
    if (chdir(work) != 0) return 3;

    char docs[1024], save_dir[1100], save_sub[1120], save_file[1150], backup_file[1150];
    snprintf(docs, sizeof docs, "%s/Documents", work);
    snprintf(save_dir, sizeof save_dir, "%s/save", docs);
    snprintf(save_sub, sizeof save_sub, "%s/slot0", save_dir);
    snprintf(save_file, sizeof save_file, "%s/progress.sav", save_sub);
    snprintf(backup_file, sizeof backup_file, "%s/save-before-cheats/slot0/progress.sav", docs);
    mkdir(docs, 0755);
    mkdir(save_dir, 0755);
    mkdir(save_sub, 0755);
    write_file(save_file, "PRE-CHEAT-SAVE");
    setenv("TOTK_PROFILE_DIR", save_dir, 1);

    uint8_t *mem = mmap(NULL, MAP_SIZE, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(mem != MAP_FAILED, "mmap failed");
    g_main_mod = (Module){
        .name = "main", .digest = "0000000000000000000000000000000000000000000000000000000000000000",
        .file_size = MAP_SIZE, .size = MAP_SIZE,
        .text_end = 0x02C00000, .ro_off = 0x02C00000, .data_off = DATA_OFF,
        .patch_off = IMAGE, .key_off = IMAGE, .base = mem,
    };

    /* Initialize paths and module without spawning cheat_thread so run_all() ticks are 100% deterministic. */
    CHECK(read_build_id() == 1, "read_build_id");
    CHECK(find_data_dir() == 1, "find_data_dir");
    main_base = g_main_mod.base; main_size = g_main_mod.key_off; ro_size = g_main_mod.data_off & ~3ull;
    started = 1;

    char cdir[1100], ctxt[1100], cenabled[1100];
    CHECK(runtime_cheats_dir(cdir, sizeof cdir) == 1, "cheats_dir");
    CHECK(runtime_cheats_path(ctxt, sizeof ctxt, ".txt") == 1, "cheats_path .txt");
    CHECK(runtime_cheats_path(cenabled, sizeof cenabled, ".enabled") == 1, "cheats_path .enabled");
    mkdir(cdir, 0755);

    if (!strcmp(mode, "enabled")) {
        write_file(ctxt,
            "[Startup Enabled Data]\n"
            "04000000 03009100 AABBCCDD\n\n");
        write_file(cenabled, "Startup Enabled Data\n");
    } else {
        write_file(ctxt,
            "{Auto Master Data}\n"
            "04000000 03009100 55667788\n\n");
    }
    CHECK(load_file() == 1, "load_file");
    CHECK(!file_exists(backup_file), "backup must not exist before run_all");

    /* 1. While save is busy, run_all() MUST NOT execute the cheat or create backup. */
    g_save_busy = 1;
    run_all();
    uint32_t val = 0;
    memcpy(&val, mem + DATA_OFF + 0x9100, 4);
    CHECK(val == 0u, "%s: cheat executed while save busy (val=%#x)", mode, val);
    CHECK(!file_exists(backup_file), "%s: backup created while save busy", mode);

    /* 2. Once save is idle, run_all() creates save-before-cheats FIRST, then executes the cheat. */
    g_save_busy = 0;
    run_all();
    memcpy(&val, mem + DATA_OFF + 0x9100, 4);
    uint32_t want = !strcmp(mode, "enabled") ? 0xAABBCCDDu : 0x55667788u;
    CHECK(file_exists(backup_file), "%s: save-before-cheats not created by run_all", mode);
    CHECK(val == want, "%s: cheat value got %#x want %#x", mode, val, want);
    FILE *bf = fopen(backup_file, "rb");
    char bbuf[64] = "";
    if (bf) { size_t n = fread(bbuf, 1, sizeof bbuf - 1, bf); bbuf[n] = 0; fclose(bf); }
    CHECK(!strcmp(bbuf, "PRE-CHEAT-SAVE"), "%s: backup content '%s'", mode, bbuf);

    munmap(mem, MAP_SIZE);
    printf("{\"probe\":\"run-all-backup\",\"mode\":\"%s\",\"checks\":%d,\"failures\":%d}\n", mode, checks, failures);
    return failures ? 1 : 0;
}
'''

    def test_run_all_backs_up_save_before_startup_enabled_and_master_cheats(self):
        """Regression for W3 R1 #1: backup_profile() must run inside run_all() before executing
        startup-loaded .enabled choices or auto-enabled {Master} cheats (not only runtime_cheats_set)."""
        with tempfile.TemporaryDirectory(prefix='ios-cheats-runall-backup-') as tmp:
            tmp_dir = Path(tmp)
            harness = tmp_dir / 'run_all_backup_probe.c'
            harness.write_text(self.RUN_ALL_BACKUP_HARNESS)
            exe = tmp_dir / 'probe_backup'
            build = subprocess.run(
                ['xcrun', 'clang', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
                 '-Wno-unused-function', '-DGAME_TOTK_RT=1', '-DTOTK_GAME_V143=1',
                 '-I', str(RUNTIME), str(harness), str(CHEAT_VM_C), '-o', str(exe)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(build.returncode, 0, f'build failed:\n{build.stdout}{build.stderr}')
            for mode in ('enabled', 'master'):
                with self.subTest(mode=mode):
                    work = tmp_dir / f'work_{mode}'
                    work.mkdir()
                    run = subprocess.run([str(exe), str(work), mode], capture_output=True, text=True, timeout=30)
                    self.assertEqual(run.returncode, 0, f'{mode} run failed:\n{run.stdout}{run.stderr}')
                    self.assertIn(f'"mode":"{mode}"', run.stdout)
                    self.assertIn('"failures":0}', run.stdout)

    BACKUP_RACE_HARNESS = r'''
#include <TargetConditionals.h>
#undef TARGET_OS_IPHONE
#define TARGET_OS_IPHONE 1
#include <copyfile.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

extern int g_save_busy;
extern int g_save_dirty;
extern uint64_t g_save_gen;

static int g_copyfile_action;   /* 0: normal, 1: bump gen mid-copy, 2: set dirty mid-copy */
static int g_fail_rename;

static int hooked_copyfile(const char *from, const char *to, copyfile_state_t state, copyfile_flags_t flags) {
    int rc = copyfile(from, to, state, flags);
    if (rc == 0) {
        if (g_copyfile_action == 1) g_save_gen++;
        else if (g_copyfile_action == 2) g_save_dirty = 1;
    }
    return rc;
}

static int hooked_rename(const char *from, const char *to) {
    if (g_fail_rename) {
        errno = EIO;
        return -1;
    }
    return rename(from, to);
}

#define copyfile hooked_copyfile
#define rename hooked_rename
#include "cheats.c"
#undef copyfile
#undef rename

#include <sys/mman.h>

static uint32_t g_heap[16];
static Module g_main_mod;

const Module *runtime_main_module(void) { return &g_main_mod; }
void runtime_guest_regions(uint64_t base[3], uint64_t size[3]) {
    for (int i = 0; i < 3; i++) base[i] = size[i] = 0;
    base[0] = (uintptr_t)g_heap; size[0] = sizeof g_heap;
}
uint64_t mtl_world_frame(void) { return 100; }
uint64_t dm_nvn_frame_count(void) { return 100; }
uint64_t runtime_input_buttons(void) { return 0; }

static int checks, failures;
#define CHECK(cond, ...) do { checks++; if (!(cond)) { failures++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void write_file(const char *path, const char *text) {
    FILE *f = fopen(path, "wb");
    if (!f || fwrite(text, 1, strlen(text), f) != strlen(text) || fclose(f)) exit(2);
}

static int path_exists(const char *path) {
    struct stat st;
    return lstat(path, &st) == 0;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const char *work = argv[1];
    if (chdir(work) != 0) return 3;

    char docs[1024], save_dir[1100], save_sub[1120], save_file[1150];
    char backup_dir[1120], backup_file[1160], tmp_dir[1140];
    snprintf(docs, sizeof docs, "%s/Documents", work);
    snprintf(save_dir, sizeof save_dir, "%s/save", docs);
    snprintf(save_sub, sizeof save_sub, "%s/slot0", save_dir);
    snprintf(save_file, sizeof save_file, "%s/progress.sav", save_sub);
    snprintf(backup_dir, sizeof backup_dir, "%s/save-before-cheats", docs);
    snprintf(backup_file, sizeof backup_file, "%s/slot0/progress.sav", backup_dir);
    snprintf(tmp_dir, sizeof tmp_dir, "%s.copy-%d", backup_dir, getpid());

    mkdir(docs, 0755);
    mkdir(save_dir, 0755);
    mkdir(save_sub, 0755);
    write_file(save_file, "CLEAN-SAVE-V1");
    setenv("TOTK_PROFILE_DIR", save_dir, 1);

    enum { DATA_OFF = 0x03000000, IMAGE = 0x04000000, MAP_SIZE = 0x04004000 };
    uint8_t *mem = mmap(NULL, MAP_SIZE, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(mem != MAP_FAILED, "mmap failed");
    g_main_mod = (Module){
        .name = "main", .digest = "0000000000000000000000000000000000000000000000000000000000000000",
        .file_size = MAP_SIZE, .size = MAP_SIZE,
        .text_end = 0x02C00000, .ro_off = 0x02C00000, .data_off = DATA_OFF,
        .patch_off = IMAGE, .key_off = IMAGE, .base = mem,
    };

    CHECK(read_build_id() == 1, "read_build_id");
    CHECK(find_data_dir() == 1, "find_data_dir");
    main_base = g_main_mod.base; main_size = g_main_mod.key_off; ro_size = g_main_mod.data_off & ~3ull;
    started = 1;

    char cdir[1100], ctxt[1100];
    CHECK(runtime_cheats_dir(cdir, sizeof cdir) == 1, "cheats_dir");
    CHECK(runtime_cheats_path(ctxt, sizeof ctxt, ".txt") == 1, "cheats_path");
    mkdir(cdir, 0755);
    write_file(ctxt, "[Data Cheat]\n04000000 03009100 11223344\n\n");
    CHECK(load_file() == 1, "load_file");
    int idx = -1;
    for (int i = 0; i < runtime_cheats_count(); i++)
        if (!strcmp(runtime_cheats_name(i), "Data Cheat")) idx = i;
    CHECK(idx >= 0, "found Data Cheat");

    char why[PROBLEM] = "";

    /* 1. Uncommitted dirty save (even when save_busy == 0, e.g. >3s elapsed) MUST reject backup. */
    g_save_busy = 0; g_save_dirty = 1; g_save_gen = 10;
    g_copyfile_action = 0; g_fail_rename = 0;
    CHECK(!(runtime_cheats_set(idx, 1) & CHEAT_ON), "dirty save must block cheat enable");
    CHECK(!path_exists(backup_dir), "dirty save must not create backup");
    CHECK(!path_exists(tmp_dir), "dirty save must not leave tmp");
    runtime_cheats_problem(idx, why, sizeof why);
    CHECK(why[0] != 0, "dirty save must set problem[k]");

    /* 2. Concurrent write + commit during copyfile (gen mismatch, busy==0 && dirty==0 after):
       MUST reject, recursively delete tmp (containing nested slot0/progress.sav), never publish backup. */
    g_save_busy = 0; g_save_dirty = 0; g_save_gen = 10;
    g_copyfile_action = 1; g_fail_rename = 0;
    why[0] = 0;
    CHECK(!(runtime_cheats_set(idx, 1) & CHEAT_ON), "gen mismatch must block cheat enable");
    CHECK(!path_exists(backup_dir), "gen mismatch must not publish backup");
    CHECK(!path_exists(tmp_dir), "gen mismatch must recursively delete tmp");
    runtime_cheats_problem(idx, why, sizeof why);
    CHECK(why[0] != 0, "gen mismatch must set problem[k]");

    /* 3. Save becomes dirty during copyfile (even if gen stayed equal):
       MUST reject, recursively delete tmp, never publish backup. */
    g_save_busy = 0; g_save_dirty = 0; g_save_gen = 20;
    g_copyfile_action = 2; g_fail_rename = 0;
    why[0] = 0;
    CHECK(!(runtime_cheats_set(idx, 1) & CHEAT_ON), "mid-copy dirty must block cheat enable");
    CHECK(!path_exists(backup_dir), "mid-copy dirty must not publish backup");
    CHECK(!path_exists(tmp_dir), "mid-copy dirty must recursively delete tmp");
    runtime_cheats_problem(idx, why, sizeof why);
    CHECK(why[0] != 0, "mid-copy dirty must set problem[k]");

    /* 4. rename(tmp, backup) failure: MUST recursively delete tmp and set problem[k]. */
    g_save_busy = 0; g_save_dirty = 0; g_save_gen = 30;
    g_copyfile_action = 0; g_fail_rename = 1;
    why[0] = 0;
    CHECK(!(runtime_cheats_set(idx, 1) & CHEAT_ON), "rename failure must block cheat enable");
    CHECK(!path_exists(backup_dir), "rename failure must not publish backup");
    CHECK(!path_exists(tmp_dir), "rename failure must recursively delete tmp");
    runtime_cheats_problem(idx, why, sizeof why);
    CHECK(why[0] != 0, "rename failure must set problem[k]");

    /* 5. Clean quiescent backup succeeds, publishes backup, leaves no tmp, clears problem[k]. */
    g_save_busy = 0; g_save_dirty = 0; g_save_gen = 30;
    g_copyfile_action = 0; g_fail_rename = 0;
    CHECK((runtime_cheats_set(idx, 1) & CHEAT_ON) != 0, "clean backup must enable cheat");
    CHECK(path_exists(backup_file), "clean backup must publish slot0/progress.sav");
    CHECK(!path_exists(tmp_dir), "clean backup must not leave tmp");
    runtime_cheats_problem(idx, why, sizeof why);
    CHECK(why[0] == 0, "clean backup must clear problem[k], got '%s'", why);

    munmap(mem, MAP_SIZE);
    printf("{\"probe\":\"backup-race-cleanup\",\"checks\":%d,\"failures\":%d}\n", checks, failures);
    return failures ? 1 : 0;
}
'''

    BACKUP_RACE_STUBS = r'''
#include <stdint.h>
int g_save_busy = 0;
int g_save_dirty = 0;
uint64_t g_save_gen = 0;
int runtime_fs_save_busy(void) { return g_save_busy; }
int runtime_fs_save_dirty(void) { return g_save_dirty; }
uint64_t runtime_fs_save_generation(void) { return g_save_gen; }
'''

    def test_backup_profile_dirty_and_generation_mismatch_cleanup(self):
        """Regression for W3 R2 #3: backup_profile() must reject uncommitted dirty saves,
        detect mid-copy generation/dirty races and rename failures, recursively remove tmp,
        never publish a torn backup, and populate problem[k]."""
        with tempfile.TemporaryDirectory(prefix='ios-cheats-backup-race-') as tmp:
            tmp_dir = Path(tmp)
            harness = tmp_dir / 'backup_race_probe.c'
            stubs = tmp_dir / 'backup_race_stubs.c'
            harness.write_text(self.BACKUP_RACE_HARNESS)
            stubs.write_text(self.BACKUP_RACE_STUBS)
            exe = tmp_dir / 'probe_backup_race'
            build = subprocess.run(
                ['xcrun', 'clang', '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
                 '-Wno-unused-function', '-DGAME_TOTK_RT=1', '-DTOTK_GAME_V143=1',
                 '-I', str(RUNTIME), str(harness), str(stubs), str(CHEAT_VM_C), '-o', str(exe)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(build.returncode, 0, f'build failed:\n{build.stdout}{build.stderr}')
            work = tmp_dir / 'work'
            work.mkdir()
            run = subprocess.run([str(exe), str(work)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, f'run failed:\n{run.stdout}{run.stderr}')
            self.assertIn('"probe":"backup-race-cleanup"', run.stdout)
            self.assertIn('"failures":0}', run.stdout)


if __name__ == '__main__':
    unittest.main()
