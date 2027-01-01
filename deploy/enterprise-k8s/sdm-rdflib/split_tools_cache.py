"""Distribute cache files over eight independent Docker layers for registry uploads."""

import sys
import tarfile
from contextlib import ExitStack
from pathlib import Path

with ExitStack() as stack:
    target = Path(sys.argv[1])
    layers = [stack.enter_context(tarfile.open(target / f"cache-{i}.tar", "w")) for i in range(8)]
    source = stack.enter_context(tarfile.open(fileobj=sys.stdin.buffer, mode="r|"))
    for member in source:
        if member.islnk():
            raise ValueError(f"Unexpected hard link: {member.name}")
        layer = min(layers, key=lambda archive: archive.offset)
        layer.addfile(member, source.extractfile(member) if member.isfile() else None)
