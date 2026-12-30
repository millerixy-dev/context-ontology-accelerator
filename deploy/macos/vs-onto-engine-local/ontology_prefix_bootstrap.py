# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Engine-process bootstrap for the namespace prefix binding guards.

Runs INSTEAD of ``uvicorn coa_ontology.main:app`` when the deployment enables
the extension (the script swaps the command when
``VS_ONTO_ENGINE_PREFIX_BINDING=1``). Order matters: the guards are injected
into the native ``coa_ontology`` modules first, then the UNMODIFIED native app
is imported and served — a request can never reach a strategy dispatch or an
accept before the guard is in place. Missing storage configuration is a
startup failure, never a silent native fallback (design.md D4: 专用配置不全
时启动失败,不悄悄降级).

With the flag off the script launches uvicorn directly, this module is never
imported, and the native engine keeps its byte-identical startup path.
"""

from __future__ import annotations

import os


def main() -> None:
    """Inject the guards, then serve the native app with the engine's env."""
    from ontology_prefix_binding import inject_engine_guard

    inject_engine_guard()

    import uvicorn

    uvicorn.run(
        "coa_ontology.main:app",
        host=os.getenv("ENGINE_HOST", "127.0.0.1"),
        port=int(os.environ["ENGINE_PORT"]),
        log_level=os.getenv("UVICORN_LOG_LEVEL", "info"),
    )


if __name__ == "__main__":
    main()
