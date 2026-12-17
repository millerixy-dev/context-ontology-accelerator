# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Entrypoint for ``python -m coa_ontology.local``.

The local management commands (import, publish, export, deploy, rollback,
rebuild, retire, status) run from here. They are deliberately not MCP tools:
a discovery caller may read a deployment but can never change one.
"""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
