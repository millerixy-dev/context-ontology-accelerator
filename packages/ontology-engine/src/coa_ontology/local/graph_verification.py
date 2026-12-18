# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Alias of :mod:`coa_model_runtime.graph_verification` at its original import path.

The read side of the local model store moved to the shared `coa-model-runtime`
library so Serve can verify a model snapshot without the modelling engine. Model
code, the CLI, the VS01 loader and the tests keep importing
`coa_ontology.local.graph_verification`.

This module replaces itself with the shared module object rather than wrapping
it, so the two paths are literally the same module: an attribute set on one
(`monkeypatch.setattr` on a function the implementation calls) is visible to
the other, and `isinstance` checks see one class, not two.
"""

import sys

from coa_model_runtime import graph_verification as _impl

sys.modules[__name__] = _impl
