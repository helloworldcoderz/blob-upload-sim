from __future__ import annotations

import os

import pytest

from blob_upload.scan import SourceError, scan


def make_tree(root):
    (root / "reports" / "2026" / "q2").mkdir(parents=True)
    (root / "a.txt").write_bytes(b"12345")
    (root / "reports" / "2026" / "q1.csv").write_bytes(b"x" * 10)
    (root / "reports" / "2026" / "q2" / "detail.json").write_bytes(b"{}")
    (root / "empty.bin").write_bytes(b"")
    (root / "empty-folder").mkdir()


def try_symlink(target, link, is_dir=False):
    try:
        os.symlink(target, link, target_is_directory=is_dir)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlinks on this platform/user")


def test_nested_tree_counts(source_dir):
    make_tree(source_dir)
    result = scan(source_dir)
    assert result.file_count == 4  # includes the zero-byte file
    assert result.total_bytes == 5 + 10 + 2 + 0
    assert result.skipped_symlinks == ()
    assert result.unreadable == ()


def test_empty_directory(source_dir):
    result = scan(source_dir)
    assert (result.file_count, result.total_bytes) == (0, 0)


def test_symlink_to_file_skipped(source_dir, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret-ish")
    (source_dir / "real.txt").write_bytes(b"ok")
    try_symlink(outside, source_dir / "link.txt")
    result = scan(source_dir)
    assert result.file_count == 1
    assert result.total_bytes == 2
    assert result.skipped_symlinks == ("link.txt",)


def test_symlink_to_directory_not_followed(source_dir, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"x" * 100)
    (source_dir / "sub").mkdir()
    try_symlink(outside, source_dir / "sub" / "linkdir", is_dir=True)
    result = scan(source_dir)
    assert result.file_count == 0
    assert result.skipped_symlinks == ("sub/linkdir",)


def test_relative_paths_use_forward_slashes(source_dir, tmp_path):
    (source_dir / "x" / "y").mkdir(parents=True)
    try_symlink(tmp_path, source_dir / "x" / "y" / "l", is_dir=True)
    assert scan(source_dir).skipped_symlinks == ("x/y/l",)


def test_missing_root_raises(tmp_path):
    with pytest.raises(SourceError):
        scan(tmp_path / "missing")


def test_file_as_root_raises(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"")
    with pytest.raises(SourceError):
        scan(f)


def test_unreadable_subdirectory_recorded(source_dir, monkeypatch):
    (source_dir / "ok").mkdir()
    (source_dir / "ok" / "f.txt").write_bytes(b"1")
    (source_dir / "locked").mkdir()

    real_walk = os.walk

    def fake_walk(top, topdown=True, onerror=None, followlinks=False):
        for dirpath, dirnames, filenames in real_walk(top, topdown, onerror, followlinks):
            if "locked" in dirnames:
                dirnames.remove("locked")
                err = PermissionError(13, "Permission denied")
                err.filename = os.path.join(dirpath, "locked")
                onerror(err)
            yield dirpath, dirnames, filenames

    monkeypatch.setattr("blob_upload.scan.os.walk", fake_walk)
    result = scan(source_dir)
    assert result.file_count == 1
    assert result.unreadable == ("locked",)


def test_scan_never_opens_files(source_dir, monkeypatch):
    make_tree(source_dir)

    def no_open(*a, **k):
        raise AssertionError("scan must not open files")

    monkeypatch.setattr("builtins.open", no_open)
    assert scan(source_dir).file_count == 4


def _walk_raising_for(name):
    """Wrap os.walk so listing a directory called `name` fails, as a root-only dir does in the pod."""
    real_walk = os.walk

    def fake_walk(top, topdown=True, onerror=None, followlinks=False):
        for dirpath, dirnames, filenames in real_walk(top, topdown, onerror, followlinks):
            if os.path.basename(dirpath) == name and dirpath != os.fspath(top):
                err = PermissionError(13, "Permission denied")
                err.filename = dirpath
                onerror(err)
                dirnames[:] = []
                continue
            yield dirpath, dirnames, filenames

    return fake_walk


def test_root_lost_and_found_ignored_even_if_unreadable(source_dir, monkeypatch):
    (source_dir / "a.txt").write_bytes(b"123")
    (source_dir / "lost+found").mkdir()
    (source_dir / "lost+found" / "#12345").write_bytes(b"x" * 50)
    monkeypatch.setattr("blob_upload.scan.os.walk", _walk_raising_for("lost+found"))
    result = scan(source_dir)
    assert result.file_count == 1  # the file inside lost+found is not counted
    assert result.total_bytes == 3
    assert result.unreadable == ()  # and the unreadable dir is not an error
    assert result.skipped_symlinks == ()


def test_root_lost_and_found_ignored_when_readable(source_dir):
    (source_dir / "lost+found").mkdir()
    (source_dir / "lost+found" / "orphan").write_bytes(b"x" * 7)
    result = scan(source_dir)
    assert (result.file_count, result.total_bytes, result.unreadable) == (0, 0, ())


def test_nested_lost_and_found_is_a_normal_folder(source_dir, monkeypatch):
    (source_dir / "sub" / "lost+found").mkdir(parents=True)
    (source_dir / "sub" / "lost+found" / "f.txt").write_bytes(b"12")
    assert scan(source_dir).file_count == 1  # counted like any other folder

    monkeypatch.setattr("blob_upload.scan.os.walk", _walk_raising_for("lost+found"))
    assert scan(source_dir).unreadable == ("sub/lost+found",)  # and still an error if unreadable


def test_root_lost_and_found_file_is_a_normal_file(source_dir):
    (source_dir / "lost+found").write_bytes(b"1234")
    result = scan(source_dir)
    assert (result.file_count, result.total_bytes) == (1, 4)


def test_root_lost_and_found_symlink_still_reported(source_dir, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    try_symlink(outside, source_dir / "lost+found", is_dir=True)
    assert scan(source_dir).skipped_symlinks == ("lost+found",)
