# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire native DAOs and the authorization service to the controlled endpoint.

The endpoint environment must be installed before importing the native DAO
modules so boto3 reads the single loopback endpoint and fail-fast config.
"""

from __future__ import annotations

import os
from typing import Any

from .service import AuthorizationService

_GLOBAL_GRANT_KEY = "RRM_TABLE_NAME"
_ROLES_KEY = "ROLES_TABLE_NAME"


def build_service() -> AuthorizationService:
    """Build the authorization service from native DAOs on the installed endpoint."""
    from coa_common.aws_config import sync_boto_config
    from coa_common.dao import DynamoDBDAO
    from coa_common.data_restrictions import read_principal_grants  # noqa: F401  # import gate for native modules

    region = os.environ["AWS_REGION"]
    grant_table = os.environ[_GLOBAL_GRANT_KEY]
    roles_table = os.environ[_ROLES_KEY]
    config = sync_boto_config()
    grant_dao = DynamoDBDAO(grant_table, region=region, config=config)
    roles_dao = DynamoDBDAO(roles_table, region=region, config=config)
    return AuthorizationService(candidate_dao=grant_dao, base_dao=grant_dao, policy_dao=roles_dao)


def verify_native_modules() -> dict[str, Any]:
    """Report the loaded native module paths for startup audit (no secrets)."""
    import coa_authorization.policy_evaluator as evaluator
    import coa_authorization.policy_loader as loader
    import coa_common.dao.dynamodb as dao
    import coa_common.data_restrictions as restrictions

    return {
        "dao": str(dao.__file__),
        "restrictions": str(restrictions.__file__),
        "policy_loader": str(loader.__file__),
        "policy_evaluator": str(evaluator.__file__),
    }
