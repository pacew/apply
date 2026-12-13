"""Every file in the working tree must be readable by everyone, and an
executable file must be executable by everyone.

The DSH file tools create a new file mode 600.  Apache runs the program server
as ``www-data``, so a 600 file under ``server/`` turns the next request into a
500 ("PermissionError" in the error log).  This test catches that before the CGI
does.

Run from the repository root:

    python3 -m pytest tests/test_file_permissions.py

The check covers every regular file under the repository.  ``.git``, the
tool caches and ``__pycache__`` are skipped: they are generated, not part of the
working tree, and their modes belong to the tool.
"""

import os
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".pytest_cache", ".mypy_cache", ".ruff_cache", "__pycache__"}


def _files():
    """Every regular, non-symlink file under ROOT, skipping the tool caches."""
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        for name in names:
            path = Path(base) / name
            if path.is_symlink() or not path.is_file():
                continue
            yield path


def _offenders(test):
    bad = []
    for path in _files():
        mode = path.stat().st_mode
        if test(mode):
            bad.append("%s (mode %04o)" % (path.relative_to(ROOT), stat.S_IMODE(mode)))
    return bad


def test_every_file_is_readable_by_all():
    """r for the owner, the group and everyone else: mode -r--r--r-- at least."""
    bad = _offenders(lambda mode: (mode & 0o444) != 0o444)
    assert not bad, (
        "These files are missing a read bit.  Everyone (including www-data) must "
        "be able to read every file in the tree:\n  " + "\n  ".join(bad)
    )


def test_executable_files_are_executable_by_all():
    """A file with owner-execute must also have group and world execute."""
    def missing_other_execute(mode):
        return bool(mode & 0o100) and (mode & 0o011) != 0o011

    bad = _offenders(missing_other_execute)
    assert not bad, (
        "These files are executable by the owner but not by the group and the "
        "world.  Use mode 755 or 775, not 700 or 744:\n  " + "\n  ".join(bad)
    )
