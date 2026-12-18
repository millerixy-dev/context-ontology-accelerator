# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Alias of :mod:`coa_model_runtime.test_binding` at its original import path.

The disposable-test binding store moved to the shared `coa-model-runtime`
library so the VS02 query chain (Serve side) and the fixtures (Model side)
verify the same records. This module replaces itself with the shared module
object rather than wrapping it, so the two paths are literally the same module.
"""

import sys

from coa_model_runtime import test_binding as _impl

sys.modules[__name__] = _impl
