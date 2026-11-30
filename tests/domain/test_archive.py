import io
import stat
import zipfile

import pytest

from workshop.domain.archive import ArchiveError, ArchiveLimits, read_zip, split_package_root
from workshop.domain.digest import package_digest

FILES = {
    "demo/SKILL.md": b"---\nname: demo\ndescription: Demo.\n---\r\n",
    "demo/references/guide.md": b"# Guide\r\n",
    "demo/references/nested/deep.md": b"# Deep\n",
    "demo/assets/logo.bin": bytes(range(256)),
}


def make_zip(entries, *, order=None, mode=None, dirs=(), compression=zipfile.ZIP_DEFLATED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for d in dirs:
            archive.writestr(zipfile.ZipInfo(d), b"")
        for name in order or entries:
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 2, 3, 4, 5))
            info.compress_type = compression
            if mode is not None:
                info.external_attr = mode << 16
            archive.writestr(info, entries[name])
    return buffer.getvalue()


def test_round_trip_preserves_bytes():
    assert read_zip(make_zip(FILES)) == FILES


def test_order_dirs_and_metadata_do_not_change_the_digest():
    a = read_zip(make_zip(FILES))
    b = read_zip(
        make_zip(
            FILES,
            order=list(reversed(FILES)),
            mode=stat.S_IFREG | 0o755,
            dirs=["demo/", "demo/empty/"],
            compression=zipfile.ZIP_STORED,
        )
    )
    assert split_package_root(a) == split_package_root(b)
    assert package_digest(split_package_root(a)[1]) == package_digest(split_package_root(b)[1])


def test_split_package_root():
    root, package = split_package_root(read_zip(make_zip(FILES)))
    assert root == "demo"
    assert set(package) == {
        "SKILL.md",
        "references/guide.md",
        "references/nested/deep.md",
        "assets/logo.bin",
    }


@pytest.mark.parametrize(
    "files",
    [
        {"demo/SKILL.md": b"", "other/SKILL.md": b""},
        {"SKILL.md": b""},
        {"demo/README.md": b""},
    ],
)
def test_split_package_root_rejects_bad_layouts(files):
    with pytest.raises(ArchiveError):
        split_package_root(files)


@pytest.mark.parametrize(
    "name",
    ["../evil.md", "/abs.md", "demo/../../evil.md", "demo\\evil.md", "demo//x.md"],
)
def test_bad_entry_names_are_rejected(name):
    with pytest.raises(ArchiveError):
        read_zip(make_zip({"demo/SKILL.md": b"", name: b"x"}))


def test_symlinks_are_rejected():
    with pytest.raises(ArchiveError, match="links"):
        read_zip(make_zip({"demo/link": b"/etc/passwd"}, mode=stat.S_IFLNK | 0o777))


def test_case_fold_collision_is_rejected():
    with pytest.raises(ArchiveError, match="case-fold"):
        read_zip(make_zip({"demo/SKILL.md": b"", "demo/skill.md": b""}))


def test_duplicate_entries_are_rejected():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive, pytest.warns(UserWarning):
        archive.writestr("demo/SKILL.md", b"a")
        archive.writestr("demo/SKILL.md", b"b")
    with pytest.raises(ArchiveError, match="duplicate"):
        read_zip(buffer.getvalue())


def test_file_count_limit():
    files = {f"demo/{i}.md": b"" for i in range(3)}
    with pytest.raises(ArchiveError, match="more than 2 files"):
        read_zip(make_zip(files), ArchiveLimits(max_files=2))


def test_expanded_size_limits_are_enforced_while_decompressing():
    bomb = {"demo/SKILL.md": b"\0" * 100_000}
    with pytest.raises(ArchiveError, match="expands beyond"):
        read_zip(make_zip(bomb), ArchiveLimits(max_file_bytes=10_000))
    two = {"demo/a": b"\0" * 6_000, "demo/b": b"\0" * 6_000}
    with pytest.raises(ArchiveError, match="archive expands beyond"):
        read_zip(make_zip(two), ArchiveLimits(max_total_bytes=10_000))


def test_forged_header_size_does_not_bypass_the_limit():
    data = bytearray(make_zip({"demo/SKILL.md": b"\0" * 100_000}))
    # Rewrite the declared uncompressed size (central directory) to 1 byte.
    central = data.rfind(b"PK\x01\x02")
    data[central + 24 : central + 28] = (1).to_bytes(4, "little")
    with pytest.raises(ArchiveError):
        read_zip(bytes(data), ArchiveLimits(max_file_bytes=10_000))


def test_non_utf8_flagged_non_ascii_name_is_rejected():
    data = bytearray(make_zip({"demo/SKILL.md": b"", "demo/café.md": b""}))
    # Clear the UTF-8 flag (bit 11) on every central directory entry.
    pos = data.find(b"PK\x01\x02")
    while pos != -1:
        flags = int.from_bytes(data[pos + 8 : pos + 10], "little") & ~0x800
        data[pos + 8 : pos + 10] = flags.to_bytes(2, "little")
        pos = data.find(b"PK\x01\x02", pos + 4)
    with pytest.raises(ArchiveError):
        read_zip(bytes(data))


def test_not_a_zip():
    with pytest.raises(ArchiveError, match="not a ZIP"):
        read_zip(b"plain text")
