"""Probe a dedicated NFS test directory; run hold/contend on separate worker nodes."""

import argparse
import fcntl
import os
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path


def probe_io(root: Path) -> None:
    """Exercise application file flush, rename, read and directory flush operations."""
    with tempfile.TemporaryDirectory(prefix=".coa-io-", dir=root) as directory:
        parent = Path(directory)
        staged, published = parent / "staged", parent / "published"
        with staged.open("xb") as stream:
            stream.write(b"coa-storage-probe\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, published)
        if published.read_bytes() != b"coa-storage-probe\n":
            raise RuntimeError("renamed file contents differ")
        descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    print("File write/fsync/atomic rename/read/directory fsync passed")


def probe_locks(root: Path, mode: str, seconds: float) -> None:
    """Verify both flock and POSIX record locking using dedicated probe files."""
    directory = root / ".coa-lock-probe"
    directory.mkdir(mode=0o770, exist_ok=True)
    with ExitStack() as stack:
        for filename, operation in (("flock.lock", fcntl.flock), ("posix.lock", fcntl.lockf)):
            stream = stack.enter_context((directory / filename).open("a+b"))
            try:
                operation(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if mode != "contend":
                    raise
            else:
                if mode == "contend":
                    raise RuntimeError(f"{filename} was not blocked; verify the remote holder is running")
        if mode == "hold":
            print("LOCKS_HELD", flush=True)
            time.sleep(seconds)
        elif mode == "contend":
            print("Both remote locks blocked the contender")
        else:
            print("Both locks acquired after the holder released them")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mode", choices=("io", "hold", "contend", "acquire"), default="io")
    parser.add_argument("--seconds", type=float, default=60)
    arguments = parser.parse_args()
    if not arguments.directory.is_absolute() or not arguments.directory.is_dir():
        parser.error("directory must be an existing absolute dedicated volume directory")
    if not 0 < arguments.seconds <= 60:
        parser.error("seconds must be greater than zero and at most 60")
    if arguments.mode == "io":
        probe_io(arguments.directory)
    else:
        probe_locks(arguments.directory, arguments.mode, arguments.seconds)
