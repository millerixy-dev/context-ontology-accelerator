# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Self-hosted SDM connector package (VS-SDM-01).

Modules are imported directly (``sdm_connector.registry``, ``sdm_connector.entry``)
so lightweight consumers never pull the dedicated entry's native handler chain.
"""
