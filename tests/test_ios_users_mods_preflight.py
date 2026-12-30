"""Tests for iOS W3-3 components:
1. .mods-verified-v1 (mods_proof) fast verification cache enabled on iOS for NS1/NS2 Zelda (romfs.c).
2. Sandbox-safe png_icon() replacing sips in build_port_ipa.py.
3. SHELL_PORT-safe user_profile_view.{h,m} (up to 8 local users + timestamped save ZIP export).
4. SHELL_PORT-safe preflight_check.{h,m} (seed pack free space >= pack*2.2 + 512MB + <=4GB memory hint).
"""
import hashlib
import importlib.util
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'games/totk/ios/tools'
SOURCES = ROOT / 'games/totk/ios/Sources'
RUNTIME = ROOT / 'games/totk/runtime'
NVN_INC = ROOT / 'games/totk/third_party/d2r_gfx/gfx/nvn/include'

sys.path.insert(0, str(ROOT / 'tests'))
import test_file_handles as handles  # noqa: E402
import test_start_notice  # noqa: E402


def _sdk_path(sdk_name: str) -> str | None:
    if sys.platform != 'darwin':
        return None
    r = subprocess.run(['xcrun', '--sdk', sdk_name, '--show-sdk-path'], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def _fake_romfs(folder: Path, files: dict[str, bytes]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    names = sorted(files)
    entries = bytearray()
    strings = bytearray()
    image = bytearray()
    for name in names:
        data = files[name]
        name_off = len(strings)
        raw_name = name.encode() + b'\0'
        strings += raw_name
        entries += struct.pack('<QQII', len(image), len(data), name_off, len(raw_name))
        image += data
    strings_off = 24 + len(entries)
    index = b'TOTKRFS1' + struct.pack('<QQ', len(names), strings_off) + bytes(entries) + bytes(strings)
    (folder / 'runtime-index.bin').write_bytes(index)
    (folder / 'romfs.bin').write_bytes(bytes(image))
    return folder


def _write_overlay(folder: Path, entries: list[tuple[str, bytes, bytes | None]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    lines = ['# path\tsize\tsha256\toriginal_sha256']
    for rel, content, orig in entries:
        target = folder / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        sha = hashlib.sha256(content).hexdigest()
        orig_sha = '-' if orig is None else hashlib.sha256(orig).hexdigest()
        lines.append(f'{rel}\t{len(content)}\t{sha}\t{orig_sha}')
    (folder / 'manifest.tsv').write_text('\n'.join(lines) + '\n')


def _write_png(path: Path, size: int = 32) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    row = b'\0' + (b'\x30\x80\xff\xff' * size)
    raw = zlib.compress(row * size, 6)
    ihdr = struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', raw) + chunk(b'IEND', b''))


def _load_build_port_ipa():
    sys.path.insert(0, str(TOOLS))
    spec = importlib.util.spec_from_file_location('test_build_port_ipa', TOOLS / 'build_port_ipa.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BuildPortIpaNoSips(unittest.TestCase):
    def test_zero_sips_references_and_uses_png_icon(self):
        src = (TOOLS / 'build_port_ipa.py').read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'\bsips\b', src, re.IGNORECASE), 'build_port_ipa.py must not reference sips')
        self.assertIn('png_icon', src)
        self.assertIn('render_icons(', src)

    def test_render_icons_delegates_all_sizes_to_png_icon(self):
        mod = _load_build_port_ipa()
        calls = []

        def fake_png_icon(source, pixels, out, log, env):
            calls.append((Path(source), pixels, Path(out), Path(log)))
            Path(out).write_bytes(b'PNG')

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src_icon = root / 'AppIcon.png'
            src_icon.write_bytes(b'src')
            icons_dir = root / 'icons'
            logs = root / 'logs'
            fake_totk = types.SimpleNamespace(png_icon=fake_png_icon)
            with mock.patch.object(mod, '_totk_build_ipa', return_value=fake_totk):
                written = mod.render_icons(src_icon, icons_dir, logs, {})
            self.assertEqual([p.name for p in written], [n for n, _ in mod.ICONS])
            self.assertEqual([px for _, px, _, _ in calls], [px for _, px in mod.ICONS])
            self.assertTrue(all(p.is_file() for p in written))

            # Missing icon leaves icons_dir empty cleanly.
            with mock.patch.object(mod, '_totk_build_ipa', return_value=fake_totk):
                empty = mod.render_icons(root / 'missing.icns', icons_dir, logs, {})
            self.assertEqual(empty, [])
            self.assertEqual(list(icons_dir.iterdir()), [])

    @unittest.skipUnless(sys.platform == 'darwin' and Path('/usr/bin/osascript').exists(), 'needs macOS osascript')
    def test_render_icons_produces_real_pngs_of_expected_dimensions(self):
        mod = _load_build_port_ipa()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src_icon = root / 'icon.png'
            _write_png(src_icon, 64)
            icons_dir = root / 'icons'
            logs = root / 'logs'
            written = mod.render_icons(src_icon, icons_dir, logs, dict(os.environ))
            self.assertEqual(len(written), len(mod.ICONS))
            for out, (_, px) in zip(written, mod.ICONS):
                data = out.read_bytes()
                self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n', out.name)
                w, h = struct.unpack('>II', data[16:24])
                self.assertEqual((w, h), (px, px), out.name)


@unittest.skipUnless(sys.platform == 'darwin' and handles.compiler(), 'needs macOS clang and CoreFoundation')
class RomfsIosModsProof(unittest.TestCase):
    HARNESS = r'''
#include <CoreFoundation/CoreFoundation.h>
#include <TargetConditionals.h>
#ifdef TEST_FORCE_IOS
#undef TARGET_OS_IPHONE
#define TARGET_OS_IPHONE 1
#endif
static SInt32 shown_notice(CFTimeInterval timeout, CFOptionFlags flags, CFURLRef icon, CFURLRef sound, CFURLRef localization,
                           CFStringRef header, CFStringRef message, CFStringRef button) __attribute__((unused));
#define CFUserNotificationDisplayNotice shown_notice
#include HANDLE_SOURCE
#undef CFUserNotificationDisplayNotice

static SInt32 __attribute__((unused)) shown_notice(CFTimeInterval timeout, CFOptionFlags flags, CFURLRef icon, CFURLRef sound, CFURLRef localization,
                           CFStringRef header, CFStringRef message, CFStringRef button) {
    (void)timeout; (void)flags; (void)icon; (void)sound; (void)localization; (void)header; (void)message; (void)button;
    return 0;
}
_Noreturn void runtime_fail(const char *message) {
    printf("ended\t%s\n", message);
    exit(0);
}
int runtime_setting_word(const char *name, char *word, size_t size) { (void)name; (void)word; (void)size; return 0; }
uint64_t runtime_output_res_extra_bytes(void) { return 0; }
int runtime_output_res(unsigned *w, unsigned *h) { *w = 1920; *h = 1080; return 0; }
int runtime_render_res(unsigned *w, unsigned *h) { *w = 0; *h = 0; return 0; }

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    char path[2048];
    snprintf(path, sizeof path, "%s/runtime-index.bin", argv[1]);
    int fd = open(path, O_RDONLY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st)) return 2;
    index_size = (size_t)st.st_size;
    index_bytes = malloc(index_size);
    if (read(fd, index_bytes, index_size) != (ssize_t)index_size) return 2;
    close(fd);
    memcpy(&file_count, index_bytes + 8, 8);
    memcpy(&strings_offset, index_bytes + 16, 8);
    snprintf(path, sizeof path, "%s/romfs.bin", argv[1]);
    if ((image_fd = open(path, O_RDONLY)) < 0) return 2;
    romfs_image_sha256 = "0000000000000000000000000000000000000000000000000000000000000001";
    overlay_init();
    for (int i = 2; i < argc; i++) {
        uint64_t idx = file_index(argv[i]);
        uint32_t slot = idx == UINT64_MAX ? 0 : overlay_slot(idx);
        printf("%s\t%s\n", argv[i], idx == UINT64_MAX ? "missing" : slot ? overlays[slot - 1].path : "original");
    }
    return 0;
}
'''

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        folder = Path(cls._tmp.name)
        (folder / 'stubs.c').write_text(test_start_notice.STUBS)
        (folder / 'harness.c').write_text(cls.HARNESS)
        for header, text in handles.GENERATED.items():
            (folder / header).write_text(text)
        source = RUNTIME / 'romfs.c'
        cls.programs = {}
        variants = (
            ('totk_ios', ['-DTEST_FORCE_IOS=1']),
            ('botw_ios', ['-DTEST_FORCE_IOS=1', '-DGAME_BOTW=1']),
            ('tk2_ios', ['-DTEST_FORCE_IOS=1', '-DGAME_TOTK2=1', '-DGAME_NS2=1']),
            ('bw2_ios', ['-DTEST_FORCE_IOS=1', '-DGAME_BOTW2=1', '-DGAME_NS2=1']),
            ('dkb_ios', ['-DTEST_FORCE_IOS=1', '-DGAME_DKB=1', '-DGAME_NS2=1']),
        )
        for name, defs in variants:
            flags = ['-DGAME_TOTK_RT=1', *defs, *handles.includes(ROOT / 'games/totk'), f'-I{folder}']
            prog, problem = handles.build(
                folder, f'romfs_{name}',
                [(folder / 'harness.c', [f'-DHANDLE_SOURCE="{source}"']), (folder / 'stubs.c', [])],
                flags, ['-framework', 'CoreFoundation'],
            )
            if not prog:
                raise AssertionError(f'{name}: {problem}')
            cls.programs[name] = prog

    def _run(self, which: str, romfs: Path, mods: Path, proof: Path, target: str, *, verify: str | None = None):
        env = dict(
            TOTK_ROMFS_PATCHES='0',
            TOTK_ROMFS_MODS=str(mods),
            TOTK_ROMFS_PROOF_DIR=str(proof),
        )
        if verify:
            env['TOTK_ROMFS_VERIFY'] = verify
        ran = subprocess.run([self.programs[which], str(romfs), target], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        out = dict(line.split('\t', 1) for line in ran.stdout.splitlines() if '\t' in line)
        return out, ran.stderr

    def test_ios_zelda_variants_use_mods_proof_and_honor_full_verify(self):
        orig_a = b'original-a-bytes'
        mod_a = b'modded-a-payload'
        rel = 'Model/Link.bin'
        for variant in ('totk_ios', 'botw_ios', 'tk2_ios', 'bw2_ios'):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                romfs = _fake_romfs(root / 'romfs', {rel: orig_a})
                mods = root / 'mods'
                proof = root / 'proof'
                proof.mkdir()
                _write_overlay(mods, [(rel, mod_a, orig_a)])
                proof_file = proof / '.mods-verified-v1'

                # Cold run hashes and writes .mods-verified-v1.
                out, err = self._run(variant, romfs, mods, proof, rel)
                self.assertEqual(out[rel], str(mods / rel))
                self.assertIn('hashed in', err)
                self.assertNotIn('record reused', err)
                self.assertTrue(proof_file.is_file())
                self.assertEqual(proof_file.stat().st_size, 32)

                # Warm run reuses .mods-verified-v1.
                out, err = self._run(variant, romfs, mods, proof, rel)
                self.assertEqual(out[rel], str(mods / rel))
                self.assertIn('record reused in', err)

                # TOTK_ROMFS_VERIFY=full forces full re-hash.
                out, err = self._run(variant, romfs, mods, proof, rel, verify='full')
                self.assertIn('hashed in', err)
                self.assertNotIn('record reused', err)

                # Tampering mod file invalidates cache and fails SHA-256 check.
                tampered = mods / rel
                tampered.write_bytes(b'TAMPER-a-payload')
                st = tampered.stat()
                os.utime(tampered, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
                out, err = self._run(variant, romfs, mods, proof, rel)
                self.assertIn('ended', out)
                self.assertIn('SHA-256', err)

    def test_other_ns2_game_never_writes_mods_proof_on_ios(self):
        orig_a = b'original-a-bytes'
        mod_a = b'modded-a-payload'
        rel = 'Model/Link.bin'
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            romfs = _fake_romfs(root / 'romfs', {rel: orig_a})
            mods = root / 'mods'
            proof = root / 'proof'
            proof.mkdir()
            _write_overlay(mods, [(rel, mod_a, orig_a)])
            out, err = self._run('dkb_ios', romfs, mods, proof, rel)
            self.assertEqual(out[rel], str(mods / rel))
            self.assertIn('hashed in', err)
            self.assertFalse((proof / '.mods-verified-v1').exists())

    def test_mods_proof_toctou_same_size_swap_falls_back_to_sha_and_rejects(self):
        """Regression for W3 R1 #2: swapping a same-size overlay file (even with preserved mtime)
        after mods_proof_read() or before runtime_romfs_open(), or swapping manifest.tsv after fopen(),
        must NEVER skip SHA-256 verification or write a stale .mods-verified-v1 proof."""
        toctou_harness = r'''
#include <CoreFoundation/CoreFoundation.h>
#include <TargetConditionals.h>
#undef TARGET_OS_IPHONE
#define TARGET_OS_IPHONE 1
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int g_swapped_after_proof;
static void maybe_swap_file(const char *env_src, const char *env_dst, int preserve_mtime) {
    const char *src = getenv(env_src), *dst = getenv(env_dst);
    if (!src || !*src || !dst || !*dst) return;
    struct stat orig_st;
    int have_st = preserve_mtime && stat(dst, &orig_st) == 0;
    if (rename(src, dst) != 0) { perror("rename swap"); exit(4); }
    if (have_st) {
        struct timespec times[2] = { orig_st.st_atimespec, orig_st.st_mtimespec };
        utimensat(AT_FDCWD, dst, times, 0);
    }
}

static SInt32 shown_notice(CFTimeInterval timeout, CFOptionFlags flags, CFURLRef icon, CFURLRef sound, CFURLRef localization,
                           CFStringRef header, CFStringRef message, CFStringRef button) __attribute__((unused));
#define CFUserNotificationDisplayNotice shown_notice
static int hooked_mods_proof_read(uint8_t out[32]);
#define mods_proof_read real_mods_proof_read
#include HANDLE_SOURCE
#undef mods_proof_read
#undef CFUserNotificationDisplayNotice

static SInt32 __attribute__((unused)) shown_notice(CFTimeInterval timeout, CFOptionFlags flags, CFURLRef icon, CFURLRef sound, CFURLRef localization,
                           CFStringRef header, CFStringRef message, CFStringRef button) {
    (void)timeout; (void)flags; (void)icon; (void)sound; (void)localization; (void)header; (void)message; (void)button;
    return 0;
}
_Noreturn void runtime_fail(const char *message) {
    printf("ended\t%s\n", message);
    exit(0);
}
int runtime_setting_word(const char *name, char *word, size_t size) { (void)name; (void)word; (void)size; return 0; }
uint64_t runtime_output_res_extra_bytes(void) { return 0; }
int runtime_output_res(unsigned *w, unsigned *h) { *w = 1920; *h = 1080; return 0; }
int runtime_render_res(unsigned *w, unsigned *h) { *w = 0; *h = 0; return 0; }

/* Intercept right after real_mods_proof_read() returns the cached proof: swap the target file with a
   same-size tampered file (even keeping identical mtime) BEFORE overlay_load opens overlay fds. */
static int hooked_mods_proof_read(uint8_t out[32]) {
    int ok = real_mods_proof_read(out);
    if (ok && !g_swapped_after_proof) {
        g_swapped_after_proof = 1;
        maybe_swap_file("TEST_SWAP_SRC", "TEST_SWAP_DST", 1);
    }
    return ok;
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    char path[2048];
    snprintf(path, sizeof path, "%s/runtime-index.bin", argv[1]);
    int fd = open(path, O_RDONLY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st)) return 2;
    index_size = (size_t)st.st_size;
    index_bytes = malloc(index_size);
    if (read(fd, index_bytes, index_size) != (ssize_t)index_size) return 2;
    close(fd);
    memcpy(&file_count, index_bytes + 8, 8);
    memcpy(&strings_offset, index_bytes + 16, 8);
    snprintf(path, sizeof path, "%s/romfs.bin", argv[1]);
    if ((image_fd = open(path, O_RDONLY)) < 0) return 2;
    romfs_image_sha256 = "0000000000000000000000000000000000000000000000000000000000000001";
    overlay_init();
    if (getenv("TEST_POST_INIT_SWAP_SRC")) {
        maybe_swap_file("TEST_POST_INIT_SWAP_SRC", "TEST_POST_INIT_SWAP_DST", 1);
        mount_rom("rom", NULL, 0);
        uint64_t h = 0;
        char rompath[512];
        snprintf(rompath, sizeof rompath, "rom:/%s", argv[2]);
        (void)runtime_romfs_open(&h, rompath, 1);
    }
    uint64_t idx = file_index(argv[2]);
    uint32_t slot = idx == UINT64_MAX ? 0 : overlay_slot(idx);
    printf("%s\t%s\n", argv[2], idx == UINT64_MAX ? "missing" : slot ? overlays[slot - 1].path : "original");
    return 0;
}
'''
        # Wire hook cleanly on overlay_load's call to mods_proof_read:
        folder = Path(self._tmp.name)
        patched_romfs = folder / 'romfs_toctou_hooked.c'
        romfs_text = (RUNTIME / 'romfs.c').read_text(encoding='utf-8')
        self.assertIn('if(mods_proof_read(saved_proof)&&mods_key_begin(', romfs_text)
        patched_romfs.write_text(
            romfs_text.replace('if(mods_proof_read(saved_proof)&&mods_key_begin(',
                               'if(hooked_mods_proof_read(saved_proof)&&mods_key_begin(', 1),
            encoding='utf-8',
        )
        harness_path = folder / 'toctou_harness.c'
        harness_path.write_text(toctou_harness, encoding='utf-8')
        flags = ['-DGAME_TOTK_RT=1', *handles.includes(ROOT / 'games/totk'), f'-I{folder}']
        prog, problem = handles.build(
            folder, 'romfs_toctou_ios',
            [(harness_path, [f'-DHANDLE_SOURCE="{patched_romfs}"']), (folder / 'stubs.c', [])],
            flags, ['-framework', 'CoreFoundation'],
        )
        if not prog:
            raise AssertionError(f'toctou harness build failed: {problem}')

        orig_a = b'original-a-bytes'
        mod_a = b'modded-a-payload'
        tamper_a = b'TAMPER-a-payload'  # exact same 16-byte length!
        assert len(tamper_a) == len(mod_a)
        rel = 'Model/Link.bin'

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            romfs = _fake_romfs(root / 'romfs', {rel: orig_a})
            mods = root / 'mods'
            proof = root / 'proof'
            proof.mkdir()
            _write_overlay(mods, [(rel, mod_a, orig_a)])
            proof_file = proof / '.mods-verified-v1'
            base_env = dict(TOTK_ROMFS_PATCHES='0', TOTK_ROMFS_MODS=str(mods), TOTK_ROMFS_PROOF_DIR=str(proof))

            # 1. Cold run establishes valid .mods-verified-v1.
            r1 = subprocess.run([prog, str(romfs), rel], env=base_env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn('hashed in', r1.stderr)
            saved_proof_bytes = proof_file.read_bytes()
            self.assertEqual(len(saved_proof_bytes), 32)

            # 2. Mid-flight TOCTOU: swap same-size tampered file (preserving mtime!) right after mods_proof_read().
            # Must detect fstat(fd) mismatch, fall back to full sha_range, reject, and NOT overwrite proof.
            swap_src = root / 'tamper.bin'
            swap_src.write_bytes(tamper_a)
            env_swap = dict(base_env, TEST_SWAP_SRC=str(swap_src), TEST_SWAP_DST=str(mods / rel))
            r2 = subprocess.run([prog, str(romfs), rel], env=env_swap, capture_output=True, text=True, timeout=30)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            out2 = dict(line.split('\t', 1) for line in r2.stdout.splitlines() if '\t' in line)
            self.assertIn('ended', out2, f'TOCTOU swap was NOT caught! stdout={r2.stdout} stderr={r2.stderr}')
            self.assertIn('SHA-256', r2.stderr)
            self.assertNotIn('record reused', r2.stderr)
            self.assertEqual(proof_file.read_bytes(), saved_proof_bytes, 'proof must not be overwritten on failed swap')

            # 3. Restore valid mod file (re-establish proof), then swap AFTER overlay_init() before runtime_romfs_open():
            # Overlay carries the verified fd's (dev, ino, size, mtime), so runtime_romfs_open() must reject!
            _write_overlay(mods, [(rel, mod_a, orig_a)])
            r3 = subprocess.run([prog, str(romfs), rel], env=base_env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r3.returncode, 0, r3.stderr)
            self.assertIn('hashed in', r3.stderr)
            swap_post = root / 'tamper_post.bin'
            swap_post.write_bytes(tamper_a)
            env_post = dict(base_env, TEST_POST_INIT_SWAP_SRC=str(swap_post), TEST_POST_INIT_SWAP_DST=str(mods / rel))
            r4 = subprocess.run([prog, str(romfs), rel], env=env_post, capture_output=True, text=True, timeout=30)
            self.assertEqual(r4.returncode, 0, r4.stderr)
            out4 = dict(line.split('\t', 1) for line in r4.stdout.splitlines() if '\t' in line)
            self.assertIn('ended', out4, f'post-init swap was NOT caught! stdout={r4.stdout} stderr={r4.stderr}')
            self.assertIn('changed while the game ran', out4['ended'])


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('clang'), 'needs macOS clang')
class UserProfileAndPreflightBehavior(unittest.TestCase):
    PROBE = r'''
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "user_profile_view.h"
#include "preflight_check.h"
#include "users.h"

int main(int argc, char **argv) {
    assert(argc == 3);
    const char *save_dir = argv[1];
    const char *zip_dir = argv[2];
    setenv("TOTK_PROFILE_DIR", save_dir, 1);

    @autoreleasepool {
        /* --- 1. User name validation --- */
        assert(TOTKUserProfilesSupported() == YES);
        NSString *err = nil;
        assert(!TOTKUserProfileNameIsValid(nil, &err) && err.length > 0);
        assert(!TOTKUserProfileNameIsValid(@"", &err) && err.length > 0);
        assert(!TOTKUserProfileNameIsValid(@"   \t\n  ", &err) && err.length > 0);
        assert(!TOTKUserProfileNameIsValid(@"Link\nZelda", &err) && err.length > 0);
        assert(!TOTKUserProfileNameIsValid(@"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", &err) && err.length > 0); /* 32 bytes */
        assert(TOTKUserProfileNameIsValid(@"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", &err) && err == nil);        /* 31 bytes */
        assert(TOTKUserProfileNameIsValid(@"  Link  ", &err) && err == nil);
        assert([TOTKUserProfileSanitizedName(@"  Link  ") isEqualToString:@"Link"]);
        /* 10 CJK chars = 30 UTF-8 bytes + 1 ASCII = 31 bytes (valid); 11 CJK = 33 bytes (invalid) */
        assert(TOTKUserProfileNameIsValid(@"一二三四五六七八九十A", &err) && err == nil);
        assert(!TOTKUserProfileNameIsValid(@"一二三四五六七八九十十一", &err) && err.length > 0);

        /* --- 2. runtime/users.h integration (up to 8 users) --- */
        RuntimeUser list[RUNTIME_USERS_MAX];
        assert(runtime_users_get(list, RUNTIME_USERS_MAX) == 1);
        for (int i = 1; i < RUNTIME_USERS_MAX; i++) {
            NSString *n = [NSString stringWithFormat:@"Player %d", i + 1];
            assert(TOTKUserProfileNameIsValid(n, NULL));
            assert(runtime_users_add(n.UTF8String) == i);
        }
        assert(runtime_users_get(list, RUNTIME_USERS_MAX) == RUNTIME_USERS_MAX);
        assert(runtime_users_add("Overflow") == -1);
        assert(runtime_users_choose(3) == 0);
        RuntimeUser next = {0};
        assert(runtime_users_next(&next) == 0 && strcmp(next.name, "Player 4") == 0);

        /* --- 3. Timestamped save ZIP export via NSFileCoordinatorReadingForUploading --- */
        NSDate *fixed = [NSDate dateWithTimeIntervalSince1970:1798641466];
        NSString *zipName = TOTKSaveExportZipFilename(fixed);
        assert([zipName hasPrefix:@"totk-save-"] && [zipName hasSuffix:@".zip"]);

        NSError *zipErr = nil;
        NSURL *missingZip = TOTKSaveExportCreateZip([NSURL fileURLWithPath:@"/nonexistent-totk-save-dir-xyz" isDirectory:YES],
                                                    [NSURL fileURLWithPath:@(zip_dir) isDirectory:YES], fixed, &zipErr);
        assert(missingZip == nil && zipErr != nil);

        NSURL *zipURL = TOTKSaveExportCreateZip([NSURL fileURLWithPath:@(save_dir) isDirectory:YES],
                                                [NSURL fileURLWithPath:@(zip_dir) isDirectory:YES], fixed, &zipErr);
        assert(zipURL != nil && zipErr == nil);
        printf("ZIP=%s\n", zipURL.path.UTF8String);

        /* --- 4. Preflight space formula and localized bilingual messages --- */
        uint64_t margin = 512ULL * 1024ULL * 1024ULL;
        assert(TOTKPreflightRequiredBytesForPack(0) == margin);
        assert(TOTKPreflightRequiredBytesForPack(100) == 220 + margin);
        uint64_t oneGiB = 1024ULL * 1024ULL * 1024ULL;
        assert(TOTKPreflightRequiredBytesForPack(oneGiB) == oneGiB * 2ULL + (oneGiB + 4ULL) / 5ULL + margin);

        /* Single file, directory, and split pack measurement */
        NSString *singleFile = [@(zip_dir) stringByAppendingPathComponent:@"single.pack"];
        assert([[NSData dataWithBytes:"0123456789" length:10] writeToFile:singleFile atomically:YES]);
        assert(TOTKPreflightItemBytes(singleFile) == 10);

        NSString *splitBase = [@(zip_dir) stringByAppendingPathComponent:@"split.pack"];
        assert([[NSData dataWithBytes:"12345" length:5] writeToFile:[splitBase stringByAppendingString:@".000"] atomically:YES]);
        assert([[NSData dataWithBytes:"6789012" length:7] writeToFile:[splitBase stringByAppendingString:@".001"] atomically:YES]);
        assert(TOTKPreflightItemBytes(splitBase) == 12);
        assert(TOTKPreflightItemBytes(@(save_dir)) > 0);
        assert(TOTKPreflightItemBytes(@"/nonexistent-pack-xyz") == 0);

        /* Exact threshold evaluation in zh and en */
        uint64_t req = TOTKPreflightRequiredBytesForPack(oneGiB);
        NSString *warn = nil;
        TOTKPreflightSpaceResult res = {0};
        setenv("TOTK_UI_LANG", "zh", 1);
        assert(!TOTKPreflightEvaluateSeedPackSpace(oneGiB, req - 1, &warn, &res));
        assert(!res.ok && res.packBytes == oneGiB && res.requiredBytes == req && res.availableBytes == req - 1);
        assert(warn != nil && [warn containsString:@"可用存储空间不足"]);

        setenv("TOTK_UI_LANG", "en", 1);
        assert(!TOTKPreflightEvaluateSeedPackSpace(oneGiB, req - 1, &warn, &res));
        assert(warn != nil && [warn containsString:@"Not enough free storage"]);

        assert(TOTKPreflightEvaluateSeedPackSpace(oneGiB, req, &warn, &res));
        assert(res.ok && warn == nil);

        /* Real filesystem capacity check via NSURLVolumeAvailableCapacityForImportantUsageKey */
        TOTKPreflightSpaceResult realRes = {0};
        NSString *realWarn = nil;
        BOOL realOk = TOTKPreflightCheckSeedPackSpace(singleFile, @(zip_dir), &realWarn, &realRes);
        assert(realRes.packBytes == 10 && realRes.requiredBytes == TOTKPreflightRequiredBytesForPack(10));
        assert(realRes.availableBytes > 0);
        if (realRes.availableBytes >= realRes.requiredBytes) {
            assert(realOk && realWarn == nil);
        }

        /* --- 5. <= 4GB gentle high-quality memory hint --- */
        uint64_t ram4GB = 4ULL * 1024ULL * 1024ULL * 1024ULL;
        uint64_t ram38GB = (uint64_t)(3.8 * 1024.0 * 1024.0 * 1024.0);
        uint64_t ram6GB = 6ULL * 1024ULL * 1024ULL * 1024ULL;

        setenv("TOTK_UI_LANG", "en", 1);
        NSString *mQual4 = TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_QUALITY, PP_MFX_OFF, PP_GAME_TOTK, ram4GB);
        assert(mQual4 != nil && [mQual4 containsString:@"RAM"]);
        NSString *mQual38 = TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_QUALITY, PP_MFX_OFF, PP_GAME_TOTK, ram38GB);
        assert(mQual38 != nil);
        setenv("TOTK_UI_LANG", "zh", 1);
        NSString *mQualZh = TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_QUALITY, PP_MFX_OFF, PP_GAME_TOTK, ram4GB);
        assert(mQualZh != nil && [mQualZh containsString:@"内存"]);

        /* Light presets stay silent on <= 4GB */
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_PERFORMANCE, PP_MFX_OFF, PP_GAME_TOTK, ram4GB) == nil);
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_PERFORMANCE, PP_MFX_SCENE, PP_GAME_TOTK, ram4GB) == nil);
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_ECONOMY, PP_MFX_OFF, PP_GAME_TOTK, ram4GB) == nil);

        /* Screen MetalFX or heavy custom settings trigger gentle hint on <= 4GB */
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_PERFORMANCE, PP_MFX_SCREEN, PP_GAME_TOTK, ram4GB) != nil);
        pp_picture lightCustom = {PP_HANDHELD, 960, 0, 60, 0, 0, 0};
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(&lightCustom, PP_CUSTOM, PP_MFX_OFF, PP_GAME_TOTK, ram4GB) == nil);
        pp_picture heavyCustom = {PP_HANDHELD, 1600, 0, 30, 0, 0, 0};
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(&heavyCustom, PP_CUSTOM, PP_MFX_OFF, PP_GAME_TOTK, ram4GB) != nil);
        pp_picture taaCustom = {PP_HANDHELD, 960, 1, 30, 0, 0, 0};
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(&taaCustom, PP_CUSTOM, PP_MFX_OFF, PP_GAME_TOTK, ram4GB) != nil);

        /* SHELL_PORT game enums work cleanly */
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_QUALITY, PP_MFX_OFF, PP_GAME_ACNH, ram4GB) != nil);
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_PERFORMANCE, PP_MFX_OFF, PP_GAME_ODYSSEY, ram4GB) == nil);

        /* > 4GB devices stay silent even for Quality */
        assert(TOTKPreflightLowMemoryWarningForPictureWithMemory(NULL, PP_QUALITY, PP_MFX_SCREEN, PP_GAME_TOTK, ram6GB) == nil);
    }
    puts("PASS_PROBE");
    return 0;
}
'''

    STUBS = r'''
#include <stdio.h>
#include <stdlib.h>
_Noreturn void runtime_fail(const char *m) { fprintf(stderr, "fail: %s\n", m); exit(99); }
void hle_signal_system_event(void *e) { (void)e; }
void hle_bind_system_event(void *e, int v) { (void)e; (void)v; }
'''

    def test_runtime_behavior_of_users_zip_and_preflight(self):
        mac_sdk = _sdk_path('macosx')
        if not mac_sdk:
            self.skipTest('macosx SDK unavailable')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            probe = root / 'probe.m'
            stubs = root / 'stubs.c'
            exe = root / 'probe'
            probe.write_text(self.PROBE)
            stubs.write_text(self.STUBS)

            save_dir = root / 'Documents/save'
            (save_dir / 'slot0').mkdir(parents=True)
            (save_dir / 'slot0/progress.dat').write_bytes(b'save-payload-123')
            zip_dir = root / 'zip_out'
            zip_dir.mkdir()

            cmd = [
                'xcrun', 'clang', '-arch', 'arm64', '-isysroot', mac_sdk,
                '-fobjc-arc', '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                '-DGAME_TOTK_RT=1',
                f'-I{SOURCES}', f'-I{RUNTIME}', f'-I{NVN_INC}',
                str(probe),
                str(SOURCES / 'user_profile_view.m'),
                str(SOURCES / 'preflight_check.m'),
                str(SOURCES / 'picture_profile.c'),
                str(RUNTIME / 'account.c'),
                str(stubs),
                '-framework', 'Foundation', '-framework', 'CoreFoundation',
                '-o', str(exe),
            ]
            build = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)

            ran = subprocess.run([str(exe), str(save_dir), str(zip_dir)], capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            self.assertIn('PASS_PROBE', ran.stdout)

            zip_line = next(l for l in ran.stdout.splitlines() if l.startswith('ZIP='))
            zip_path = Path(zip_line.split('=', 1)[1])
            self.assertTrue(zip_path.is_file())
            with zipfile.ZipFile(zip_path, 'r') as zf:
                names = zf.namelist()
                match = [n for n in names if n.endswith('slot0/progress.dat')]
                self.assertEqual(len(match), 1, names)
                self.assertEqual(zf.read(match[0]), b'save-payload-123')

    def test_ios_user_profile_ui_contract(self):
        src = (SOURCES / 'user_profile_view.m').read_text(encoding='utf-8')
        for token in (
            '#if !SHELL_PORT',
            'runtime_fs_save_busy',
            'runtime_fs_save_dirty',
            'runtime_fs_save_generation',
            'NSFileCoordinatorReadingForUploading',
            'UIActivityViewController',
            'popoverPresentationController',
            'popover.sourceView',
            'popover.sourceRect',
            'completionWithItemsHandler',
            'removeItemAtURL:zipToClean',
            'RUNTIME_USERS_MAX',
        ):
            self.assertIn(token, src)

    def test_preflight_uses_important_usage_capacity_key(self):
        src = (SOURCES / 'preflight_check.m').read_text(encoding='utf-8')
        self.assertIn('NSURLVolumeAvailableCapacityForImportantUsageKey', src)
        self.assertIn('TOTKPreflightCheckSeedPackSpace', src)
        self.assertIn('TOTKPreflightLowMemoryWarningForPicture', src)


@unittest.skipUnless(sys.platform == 'darwin', 'needs Xcode SDKs on macOS')
class CrossTargetCompileAndShellPortSymbols(unittest.TestCase):
    def test_iphoneos_and_macosx_arm64_syntax_and_shell_port_nm(self):
        ios_sdk = _sdk_path('iphoneos')
        mac_sdk = _sdk_path('macosx')
        if not ios_sdk or not mac_sdk:
            self.skipTest('iphoneos and macosx SDKs are required')

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            ios_base = [
                'xcrun', 'clang', '-arch', 'arm64', '-isysroot', ios_sdk,
                '-miphoneos-version-min=26.0', '-fobjc-arc', '-std=gnu11',
                '-Wall', '-Wextra', '-Werror',
                f'-I{SOURCES}', f'-I{RUNTIME}', f'-I{NVN_INC}',
            ]
            mac_base = [
                'xcrun', 'clang', '-arch', 'arm64', '-isysroot', mac_sdk,
                '-fobjc-arc', '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                f'-I{SOURCES}', f'-I{RUNTIME}', f'-I{NVN_INC}',
            ]

            # user_profile_view.m and preflight_check.m across Zelda + SHELL_PORT builds
            for name, defs, is_port in (
                ('totk', ['-DGAME_TOTK_RT=1'], False),
                ('botw', ['-DGAME_BOTW=1'], False),
                ('tk2', ['-DGAME_TOTK2=1', '-DGAME_NS2=1'], False),
                ('bw2', ['-DGAME_BOTW2=1', '-DGAME_NS2=1'], False),
                ('acnh', ['-DGAME_ACNH=1'], True),
                ('odyssey', ['-DGAME_ODYSSEY=1'], True),
            ):
                for src_name in ('user_profile_view.m', 'preflight_check.m'):
                    obj = tmp / f'{src_name}_{name}.o'
                    r = subprocess.run([*ios_base, *defs, '-c', str(SOURCES / src_name), '-o', str(obj)],
                                       capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, f'iphoneos {name} {src_name}:\n{r.stderr}')

                    nm = subprocess.run(['nm', '-u', str(obj)], capture_output=True, text=True, check=True)
                    undef_users = [l for l in nm.stdout.splitlines() if 'runtime_users_' in l]
                    if is_port:
                        self.assertEqual(undef_users, [], f'{name} {src_name} leaked runtime_users_*: {undef_users}')
                        undef_save = [l for l in nm.stdout.splitlines() if 'runtime_fs_save_' in l]
                        self.assertEqual(undef_save, [], f'{name} {src_name} leaked undefined runtime_fs_save_*: {undef_save}')
                    elif src_name == 'user_profile_view.m':
                        self.assertTrue(len(undef_users) >= 5, f'{name} missing runtime_users_* calls')

                    r_mac = subprocess.run([*mac_base, *defs, '-fsyntax-only', str(SOURCES / src_name)],
                                           capture_output=True, text=True)
                    self.assertEqual(r_mac.returncode, 0, f'macosx {name} {src_name}:\n{r_mac.stderr}')

            # romfs.c across totk / botw / tk2 / bw2 / dkb on iphoneos + macosx
            for name, defs in (
                ('totk', ['-DGAME_TOTK_RT=1']),
                ('botw', ['-DGAME_TOTK_RT=1', '-DGAME_BOTW=1']),
                ('tk2', ['-DGAME_TOTK_RT=1', '-DGAME_TOTK2=1', '-DGAME_NS2=1']),
                ('bw2', ['-DGAME_TOTK_RT=1', '-DGAME_BOTW2=1', '-DGAME_NS2=1']),
                ('dkb', ['-DGAME_TOTK_RT=1', '-DGAME_DKB=1', '-DGAME_NS2=1']),
            ):
                for sdk_name, base in (('iphoneos', [
                    'xcrun', 'clang', '-arch', 'arm64', '-isysroot', ios_sdk,
                    '-miphoneos-version-min=26.0', '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                    f'-I{RUNTIME}', f'-I{NVN_INC}',
                ]), ('macosx', [
                    'xcrun', 'clang', '-arch', 'arm64', '-isysroot', mac_sdk,
                    '-std=gnu11', '-Wall', '-Wextra', '-Werror',
                    f'-I{RUNTIME}', f'-I{NVN_INC}',
                ])):
                    r = subprocess.run([*base, *defs, '-fsyntax-only', str(RUNTIME / 'romfs.c')],
                                       capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, f'{sdk_name} {name} romfs.c:\n{r.stderr}')


if __name__ == '__main__':
    unittest.main()
