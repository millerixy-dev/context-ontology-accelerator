# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local control-plane API adapter for the COA web console.

The adapter serves the four read-only control-plane operations the Profile
needs (``ListPrincipalGrants(me)``, ``ListPlatformRoles``, ``ListNamespaces``,
``GetNamespaceRole``) over the native REST contract. It binds identity, Cedar
authorization and the reviewed local grant store behind explicit per-operation
registrations; every unregistered path stays closed.
"""
