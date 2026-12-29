"""Zelda (TOTK/BOTW NS1 & NS2) iOS memory & startup foundation tests.

Verifies that games/totk/runtime/services.c and the shared NVN/Metal backend bring
OOT's proven iOS memory/startup protections to GAME_TOTK_RT without changing macOS
anonymous memory or picture-quality defaults:
  - TOTK_GUEST_FILE: 1 GB sparse unlinked class-C files + F_PUNCHHOLE + disk-low exit 87
  - TOTK_MEM_CLASSES: footprint / graphics ledger / guest VM tag telemetry (weak Metal hook)
  - NVN_FILE_WIRE, res_over_working_set (95% -> 90%), shader-code pool residency exclusion
  - Multi-threaded iOS pipeline warm-up (cores-2, max 4) and 256-file pipeline archive LRU cap
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ROOT / 'games/totk/runtime/services.c'
NVN = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn'
SHARED_NVN = ROOT / 'shared/third_party/d2r_gfx/gfx/nvn'


def function_body(source: str, sig: str) -> str:
    pos = 0
    while True:
        idx = source.index(sig, pos)
        eol = source.index('\n', idx)
        if '{' in source[idx:eol]:
            break
        pos = eol + 1
    start = source.index('{', idx)
    depth = 0
    for pos in range(start, len(source)):
        ch = source[pos]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return source[start:pos + 1]
    raise AssertionError(f'unclosed function {sig}')


class TotkIosMemoryBase(unittest.TestCase):
    services = SERVICES.read_text()
    nvn_mtl = (NVN / 'nvn_mtl.m').read_text()
    hle_nvn = (NVN / 'hle_nvn.c').read_text()
    par = (SHARED_NVN / 'totk_pipeline_archive.h').read_text()

    def test_guest_files_ios_only_and_mac_stays_anonymous(self):
        start = self.services.index('#if TARGET_OS_IPHONE\n#include <os/proc.h>')
        middle = self.services.index('#else\nstatic int guest_files_init(void){return 0;}', start)
        end = self.services.index('#endif', middle)
        ios_part = self.services[start:middle]
        mac_part = self.services[middle:end]
        self.assertIn('static int guest_files_init(void){', ios_part)
        self.assertIn('static int gf_alias_release(uint64_t page){(void)page;return 0;}', mac_part)
        self.assertIn('static void gf_alias_zero(void *a){memset(a,0,4096);}', mac_part)
        self.assertIn('static void gf_heap_resized(uint64_t was,uint64_t now){(void)was;(void)now;}', mac_part)

    def test_guest_files_auto_and_sparse_unlinked_class_c(self):
        body = function_body(self.services, 'static int guest_files_init(void)')
        self.assertIn('os_proc_available_memory()', body)
        self.assertIn('getenv("TOTK_GUEST_FILE")', body)
        self.assertRegex(body, r'want=e&&\*e\?atoi\(e\)>0:room&&APP_POOL>room')
        self.assertIn('gf_chunk=1ULL<<30', body)
        self.assertIn('open_dprotected_np(path,fl,3,0,0600)', body)
        self.assertLess(body.index('gf_tab[made++]=fd'), body.index('if(unlink(path))'))
        self.assertIn('ftruncate(gf_tab[k]', body)
        self.assertIn('MAP_SHARED|MAP_FIXED,gf_tab[k],0', body)
        self.assertIn('MAP_PRIVATE|MAP_ANON|MAP_FIXED,-1,0)!=(void *)low_space', body)

    def test_memory_init_and_alias_and_heap_wiring(self):
        mem_init = function_body(self.services, 'static void memory_init(void)')
        self.assertIn('heap=low_space+HEAP_OFF;if(!guest_files_init())heap_file_backing();', mem_init)
        self.assertIn('mem_classes_start();', mem_init)

        alias = function_body(self.services, 'static uint64_t alias_map(')
        rel = alias.index('if(gf_alias_release(page))continue;')
        self.assertLess(rel, alias.index('MAP_FIXED|MAP_PRIVATE|MAP_ANON'))
        self.assertIn('gf_alias_open(low,high);', alias)
        self.assertIn('gf_alias_zero((void *)(addr+(uint64_t)i*4096))', alias)

        self.assertIn('gf_heap_resized(heap_size,size);__atomic_store_n(&heap_size,size,__ATOMIC_RELEASE);', self.services)
        resized = function_body(self.services, 'static void gf_heap_resized(')
        self.assertIn('gf_punch((uintptr_t)heap+now,(uintptr_t)heap+was)', resized)
        self.assertIn('gf_zero(heap+was,', resized)

    def test_disk_guard_and_mem_classes_telemetry(self):
        gf_thr = function_body(self.services, 'static void *gf_thread(void *arg)')
        self.assertIn('mng__fail(87,"exit-disk-low"', gf_thr)
        self.assertIn('gf_free_important()', gf_thr)
        self.assertIn('F_PUNCHHOLE', function_body(self.services, 'static void gf_punch('))
        self.assertIn('__attribute__((weak)) void mtl_mem_classes(', self.services)
        self.assertIn('getenv("TOTK_MEM_CLASSES")', function_body(self.services, 'static void mem_classes_start(void)'))
        self.assertIn('[mem-classes]', function_body(self.services, 'static void mc_report('))

    def test_disk_guard_thread_failure_rolls_back_to_anonymous(self):
        body = function_body(self.services, 'static int guest_files_init(void)')
        create_at = body.index('pthread_create(&t,NULL,gf_thread,NULL)')
        after_create = body[create_at:]
        self.assertIn('if(rc){', after_create)
        rollback = after_create[after_create.index('if(rc){'):after_create.index('pthread_detach(t);')]
        self.assertIn('gf_n=0;', rollback)
        self.assertIn('close(gf_tab[k]);', rollback)
        self.assertIn('MAP_PRIVATE|MAP_ANON|MAP_FIXED,-1,0)!=(void *)low_space', rollback)
        self.assertIn('【红】', rollback)
        self.assertIn('return 0;', rollback)
        self.assertLess(body.index('pthread_detach(t);'), body.rindex('return 1;'))

    def test_nvn_metal_and_archive_ios_hooks_enabled_for_totk_rt(self):
        self.assertIn(
            '#if TARGET_OS_IPHONE && (defined(GAME_OOT) || defined(GAME_TOTK_RT))\n#define NVN_FILE_WIRE 1',
            self.nvn_mtl,
        )
        cap = function_body(self.nvn_mtl, 'static uint64_t res_over_working_set(void) {')
        self.assertIn('#if TARGET_OS_IPHONE && (defined(GAME_OOT) || defined(GAME_TOTK_RT))', cap)
        warm = function_body(self.nvn_mtl, 'static int warm_threads(void) {')
        self.assertIn('#if TARGET_OS_IPHONE && (defined(GAME_OOT) || defined(GAME_TOTK_RT))', warm)
        self.assertIn(
            '#if defined(GAME_OOT) || (TARGET_OS_IPHONE && defined(GAME_TOTK_RT))',
            self.hle_nvn,
        )
        self.assertIn(
            '#if defined(GAME_OOT) || defined(GAME_TOTK2) || defined(GAME_BOTW2) || (TARGET_OS_IPHONE && defined(GAME_TOTK_RT))',
            self.par,
        )
        self.assertIn('#if TARGET_OS_IPHONE\nstatic int g_par_lru_live = 1;', self.par)


if __name__ == '__main__':
    unittest.main()
