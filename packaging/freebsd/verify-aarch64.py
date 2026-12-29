"""Check the finished cross-built archive in the VM without executing target code."""
import gzip
from pathlib import Path
import struct
import sys
import tarfile


ELF_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
PROGRAM_HEADER = struct.Struct("<IIQQQQQQ")
DYNAMIC_ENTRY = struct.Struct("<QQ")
ET_EXEC, ET_DYN = 2, 3
PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
PF_X = 1
DT_NULL, DT_NEEDED, DT_FLAGS_1 = 0, 1, 0x6FFFFFFB
DF_1_PIE = 0x08000000
FREEBSD_INTERP = b"/libexec/ld-elf.so.1\0"


def verify_pie(binary, metadata, path):
    # FreeBSD lld marks both dynamic and static PIE. A shared library can
    # have a nonzero entry too, so require the flag before DT_NULL.
    if PT_DYNAMIC not in metadata:
        raise ValueError(f"missing PIE dynamic table: {path}")
    offset, size = metadata[PT_DYNAMIC]
    if size % DYNAMIC_ENTRY.size:
        raise ValueError(f"partial dynamic entry: {path}")
    binary.seek(offset)
    pie = False
    for _ in range(size // DYNAMIC_ENTRY.size):
        tag, value = DYNAMIC_ENTRY.unpack(binary.read(DYNAMIC_ENTRY.size))
        if tag == DT_NULL:
            if not pie:
                raise ValueError(f"expected PIE, got a shared object: {path}")
            return
        if tag == DT_FLAGS_1:
            pie = bool(value & DF_1_PIE)
        if tag == DT_NEEDED and PT_INTERP not in metadata:
            raise ValueError(f"missing interpreter for dynamic PIE: {path}")
    raise ValueError(f"unterminated dynamic table: {path}")


def verify_executable(binary, member, path):
    header = binary.read(ELF_HEADER.size)
    if len(header) != ELF_HEADER.size or header[:8] != b"\x7fELF\x02\x01\x01\x09":
        raise ValueError(f"expected FreeBSD ELF64: {path}")
    (_, kind, machine, version, entry, phoff, shoff, _, ehsize, phsize, phnum,
     shsize, shnum, _) = ELF_HEADER.unpack(header)
    if kind not in (ET_EXEC, ET_DYN) or machine != 183 or not member.mode & 0o111:
        raise ValueError(f"expected AArch64 executable: {path}")
    if version != 1 or ehsize != ELF_HEADER.size or not entry or entry % 4:
        raise ValueError(f"invalid ELF version, header size or entry point: {path}")
    if (not phnum or phsize != PROGRAM_HEADER.size or phoff < ehsize
            or phoff + phsize * phnum > member.size):
        raise ValueError(f"invalid program header table: {path}")
    if shnum and (shsize != 64 or shoff < ehsize or shoff + shsize * shnum > member.size):
        raise ValueError(f"invalid section header table: {path}")

    binary.seek(phoff)
    entry_mapped = False
    metadata = {}
    for _ in range(phnum):
        segment, flags, offset, addr, _, filesz, memsz, _ = PROGRAM_HEADER.unpack(binary.read(phsize))
        if offset + filesz > member.size:
            raise ValueError(f"segment outside file: {path}")
        if segment == PT_LOAD:
            if filesz > memsz or addr + memsz > 1 << 64:
                raise ValueError(f"invalid load segment: {path}")
            # The first AArch64 instruction must be in file bytes, not the zero-fill tail.
            if flags & PF_X and addr <= entry and entry + 4 <= addr + filesz:
                entry_mapped = True
        elif segment in (PT_INTERP, PT_DYNAMIC):
            if segment in metadata:
                raise ValueError(f"duplicate interpreter or dynamic table: {path}")
            metadata[segment] = offset, filesz
    if not entry_mapped:
        raise ValueError(f"entry outside executable file bytes: {path}")
    if PT_INTERP in metadata:
        offset, size = metadata[PT_INTERP]
        binary.seek(offset)
        if size != len(FREEBSD_INTERP) or binary.read(size) != FREEBSD_INTERP:
            raise ValueError(f"unexpected FreeBSD interpreter: {path}")
    if kind == ET_DYN:
        verify_pie(binary, metadata, path)


def verify(archive, version):
    root = f"photocraft-{version}-freebsd-aarch64"
    if archive.name != root + ".tar.gz":
        raise ValueError(f"unexpected archive name: {archive.name}")
    binaries = {"bin/photocraft", "bin/photocraft-cli"}
    required = binaries | {
        "man/man1/photocraft-cli.1",
        "share/bash-completion/completions/photocraft-cli",
        "share/zsh/site-functions/_photocraft-cli",
        "share/fish/vendor_completions.d/photocraft-cli.fish",
    }
    seen = set()
    with gzip.open(archive, "rb") as stream, tarfile.open(fileobj=stream, mode="r:") as package:
        for member in package:
            if not member.name.startswith(root + "/"):
                continue
            path = member.name[len(root) + 1:]
            if path not in required:
                continue
            if path in seen or not member.isfile() or not member.size:
                raise ValueError(f"duplicate or invalid package file: {path}")
            if path in binaries:
                with package.extractfile(member) as binary:
                    verify_executable(binary, member, path)
            seen.add(path)
        # tar stops at its end marker. Reach gzip EOF to check the CRC and size trailer.
        while stream.read(64 * 1024):
            pass
    if required - seen:
        raise ValueError(f"missing package files: {sorted(required - seen)}")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), sys.argv[2])
