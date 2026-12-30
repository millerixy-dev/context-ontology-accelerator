# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Mechanical control-plane cases for vs-native-namespace-identity (task 2.1).

Runs against the LIVE ApiGatewayEventAdapter entry (:8337) with
VS_ONTO_ENGINE_CP_ROUTES=1 and the in-process DataZone/SSM compat listener
(:8338), using real Keycloak authorization-code + S256 PKCE logins for the
dedicated ``coa-native-web`` client — the same credential shape the native web
app presents (ID token as bearer). Every case exercises the UNMODIFIED native
authorizer + native combined handlers through the adapter; nothing here
patches native behavior.

Verified surface (design.md route list / generated ControlPlaneService OpenAPI):

  C01 GET  /roles                            platform roles, default excluded
  C02 GET  /grants                           initial platform-admin grant visible
  C03 POST /namespaces                       native 201, UUID, compat project id
  C04 GET  /namespaces                       list + maxResults/nextToken paging
  C05 GET  /namespaces/{id}                  detail, VKG UNKNOWN, no Athena
  C06 GET  /namespaces/{id}/roles            four copied domain roles
  C07 POST /namespaces/{id}/grants           domain grant for a steward user
  C08 GET  /principals/me/grants             steward self-grants read-back
  C09 DELETE /namespaces/{id}/grants/{gid}   revoke, read-back empty
  C10 rejections: duplicate name 409, bad language 400, missing name 400
  C11 unbound operations (PUT/DELETE namespace, PATCH status, PUT grants)
      -> API GW "Missing Authentication Token" 403, no business handler, no write
  C12 authorization: unauthenticated -> explicit deny; outsider create -> deny;
      forged identity headers are ignored (never copied into trusted context);
      steward cannot grant in a domain they hold no role in
  C13 preflight OPTIONS -> 200 + Smithy @cors headers, no authorizer

Namespace names created here are prefixed ``nni-case-`` so the browser-created
acceptance namespaces (task 3.3, which must NOT be preseeded) stay separate.
Evidence lands in ~/.coa-vs-native-namespace-identity/evidence/.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import urllib.parse
import uuid
from pathlib import Path

import requests

ENTRY = os.getenv("ENTRY_URL", "http://127.0.0.1:8337")
KEYCLOAK = os.getenv("COA_KEYCLOAK_BASE", "http://127.0.0.1:8081")
REALM = "coa-local-test"
CLIENT = "coa-native-web"
REDIRECT = "http://127.0.0.1:5173/authenticate/"
ADMIN = "nni-admin"
STEWARD = "nni-steward"
OUTSIDER = "nni-outsider"
REPO = Path(__file__).resolve().parents[2]


def _resolve_password() -> str:
    """Env first, then the deploy .env convention shared with seed_authz.py."""
    password = os.environ.get("COA_NNI_TEST_PASSWORD") or os.environ.get("COA_ONTO_LOCAL_TEST_PASSWORD") or ""
    if password:
        return password
    env_file = REPO / "deploy" / "macos" / "vs-onto-engine-local" / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("COA_ONTO_LOCAL_TEST_PASSWORD="):
                return line.split("=", 1)[1].strip()
    return ""


PASSWORD = _resolve_password()
if not PASSWORD:
    raise SystemExit(
        "no fixture password: set COA_NNI_TEST_PASSWORD or the deploy/macos/vs-onto-engine-local/.env entry"
    )

EVIDENCE = Path.home() / ".coa-vs-native-namespace-identity" / "evidence"
EVIDENCE.mkdir(parents=True, exist_ok=True)
WEB_ORIGIN = os.getenv("COA_NNI_WEB_ORIGIN", "http://127.0.0.1:5173")

_counter: dict = {}


def case(name: str):
    def deco(fn):
        fn._case_name = name
        return fn

    return deco


class Case:
    def __init__(self, name: str, expect: str):
        self.name = name
        self.expect = expect
        self.observed: dict = {}
        self.failed = False

    def ok(self, **observed) -> None:
        self.observed.update(observed)

    def fail(self, **observed) -> None:
        self.failed = True
        self.observed.update(observed)

    def __enter__(self) -> Case:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        status = "pass" if not self.failed else "FAIL"
        record = {"case": self.name, "expect": self.expect, "status": status, **self.observed}
        print(f"[{status}] {self.name}: {self.expect}")
        if self.failed:
            print(json.dumps(self.observed, ensure_ascii=False, default=str))
        with EVIDENCE.joinpath("control-plane-cases.jsonl").open("a") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def entry_request(
    method: str, path: str, token: str | None = None, body: dict | None = None, headers: dict | None = None
) -> tuple[int, dict, dict]:
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    if body is not None:
        h["Content-Type"] = "application/json"
    resp = requests.request(
        method,
        f"{ENTRY}{path}",
        json=body,
        headers=h,
        timeout=30,
        proxies={"http": "", "https": ""},
    )
    try:
        payload = resp.json()
    except ValueError:
        payload = {"raw": resp.text[:200]}
    return resp.status_code, payload, dict(resp.headers)


# --- Keycloak authorization-code + S256 PKCE login (headless) ---------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def login(username: str, token_type: str = "id_token") -> str:
    """One real code+PKCE login; returns the ID token by default (the native
    web's bearer), or access_token when asked."""
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(16)
    session = requests.Session()
    session.trust_env = False
    auth_url = (
        f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/auth"
        f"?client_id={CLIENT}&response_type=code&redirect_uri={urllib.parse.quote(REDIRECT)}"
        f"&scope=openid%20email%20profile&state={state}&nonce={secrets.token_urlsafe(16)}"
        f"&code_challenge={challenge}&code_challenge_method=S256"
    )
    page = session.get(auth_url, timeout=15)
    page.raise_for_status()
    match = re.search(r'<form[^>]*action="([^"]+)"', page.text)
    if not match:
        raise SystemExit("keycloak login form not found")
    action = html.unescape(match.group(1)).replace("&amp;", "&")
    cookie_header = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
    posted = session.post(
        action,
        data={"username": username, "password": PASSWORD, "credentialId": "", "login": "Sign in"},
        headers={"Cookie": cookie_header} if cookie_header else {},
        timeout=15,
        allow_redirects=False,
    )
    location = posted.headers.get("Location", "")
    if not location:
        raise SystemExit(f"login for {username} did not redirect (status {posted.status_code})")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    if "error" in query:
        raise SystemExit(f"login error for {username}: {query['error']}")
    code = query["code"][0]
    token_resp = session.post(
        f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": CLIENT,
            "code_verifier": verifier,
        },
        timeout=15,
    )
    token_resp.raise_for_status()
    return str(token_resp.json()[token_type])


def new_case_namespace(display: str) -> tuple[str, str]:
    """Create a case namespace via the native create route; returns (id, name)."""
    name = re.sub(r"[^a-z0-9]+", "-", display.lower()).strip("-")
    admin_token = login(ADMIN)
    status, payload, _ = entry_request(
        "POST",
        "/namespaces",
        admin_token,
        {"name": name, "owner": f"{ADMIN}@example.com", "displayName": display, "language": "en"},
    )
    if status != 201:
        raise SystemExit(f"case namespace create failed ({status}): {payload}")
    ns_id = payload["namespace"]["namespaceId"]
    print(f"[seed] case namespace {display} -> {ns_id}")
    return ns_id, name


# --- cases ------------------------------------------------------------------


@case("C01 platform role catalog")
def c01(admin_token: str):
    with Case("C01 GET /roles", "200 with exactly platform-admin/platform-viewer (default excluded)") as c:
        status, payload, _ = entry_request("GET", "/roles", admin_token)
        if status != 200:
            c.fail(status=status, body=payload)
            return
        roles = sorted(r["roleId"] for r in payload.get("roles", []))
        if roles != ["platform-admin", "platform-viewer"]:
            c.fail(status=200, roles=roles)
            return
        c.ok(status=200, roles=roles)


@case("C02 platform grants list")
def c02(admin_token: str):
    with Case("C02 GET /grants", "200; initial platform-admin grant for the seed admin is listed") as c:
        status, payload, _ = entry_request("GET", "/grants", admin_token)
        if status != 200:
            c.fail(status=status, body=payload)
            return
        grants = payload.get("grants", [])
        admin_grant = [
            g for g in grants if g.get("principalId") == f"{ADMIN}@example.com" and g.get("role") == "platform-admin"
        ]
        if not admin_grant:
            c.fail(status=200, grant_count=len(grants))
            return
        c.ok(status=200, grant_count=len(grants), admin_grant=admin_grant[0].get("grantId", "") != "")


@case("C03 native namespace create")
def c03(admin_token: str) -> None:
    with Case(
        "C03 POST /namespaces", "201 with fresh UUID, name/owner/language ACTIVE, compat project id, no Athena"
    ) as c:
        ns_name = f"nni-case-{uuid.uuid4().hex[:8]}"
        status, payload, _ = entry_request(
            "POST",
            "/namespaces",
            admin_token,
            {
                "name": ns_name,
                "owner": f"{ADMIN}@example.com",
                "displayName": "NNI Case Alpha",
                "description": "mechanical case",
                "language": "en",
            },
        )
        ns = payload.get("namespace", {})
        if status != 201:
            c.fail(status=status, body=payload)
            return
        ns_id = ns.get("namespaceId", "")
        checks = {
            "status": ns.get("status") == "ACTIVE",
            "owner": ns.get("owner") == f"{ADMIN}@example.com",
            "language": ns.get("language") == "en",
            "name": ns.get("name") == ns_name,
            "project_id": bool(ns.get("dataZoneProjectId")),
            "project_is_uuid": re.fullmatch(r"[0-9a-f-]{36}", ns.get("dataZoneProjectId") or "") is not None,
            "no_athena": "athenaWorkgroupName" not in ns,
            "vkg_unknown": True,
        }
        if not all(checks.values()):
            c.fail(status=201, checks=checks, ns=ns)
            return
        c.ok(status=201, namespaceId=ns_id, project_id=ns.get("dataZoneProjectId"), checks=checks)
        _counter["alpha"] = (ns_id, ns_name)


@case("C04 list and pagination")
def c04(admin_token: str, ns_id: str):
    with Case("C04 GET /namespaces", "list contains the new namespace; maxResults=1 pages via nextToken") as c:
        status, payload, _ = entry_request("GET", "/namespaces?maxResults=100", admin_token)
        if status != 200 or not any(n.get("namespaceId") == ns_id for n in payload.get("namespaces", [])):
            c.fail(status=status, found=any(n.get("namespaceId") == ns_id for n in payload.get("namespaces", [])))
            return
        status, page1, _ = entry_request("GET", "/namespaces?maxResults=1", admin_token)
        token = page1.get("nextToken")
        if not token:
            c.fail(page1_status=status, has_token=False)
            return
        status2, page2, _ = entry_request(
            "GET", f"/namespaces?maxResults=1&nextToken={urllib.parse.quote(token)}", admin_token
        )
        ids1 = {n["namespaceId"] for n in page1.get("namespaces", [])}
        ids2 = {n["namespaceId"] for n in page2.get("namespaces", [])}
        if status != 200 or status2 != 200 or ids1 & ids2:
            c.fail(page1_status=status, page2_status=status2, overlap=bool(ids1 & ids2))
            return
        c.ok(status=200, paged=True, disjoint_pages=True)


@case("C05 namespace detail")
def c05(admin_token: str, ns_id: str):
    with Case(
        "C05 GET /namespaces/{id}", "200 detail: vkgHealth UNKNOWN, no athenaWorkgroupName, project id stable"
    ) as c:
        status, payload, _ = entry_request("GET", f"/namespaces/{ns_id}", admin_token)
        ns = payload.get("namespace", {})
        if status != 200:
            c.fail(status=status, body=payload)
            return
        if ns.get("vkgHealth") != "UNKNOWN" or "athenaWorkgroupName" in ns:
            c.fail(status=200, vkg=ns.get("vkgHealth"), athena=ns.get("athenaWorkgroupName"))
            return
        c.ok(status=200, vkgHealth=ns.get("vkgHealth"), project_id=ns.get("dataZoneProjectId"), owner=ns.get("owner"))


@case("C06 domain role copies")
def c06(admin_token: str, ns_id: str):
    with Case("C06 GET /namespaces/{id}/roles", "200 with the four native domain roles copied at create") as c:
        status, payload, _ = entry_request("GET", f"/namespaces/{ns_id}/roles", admin_token)
        roles = sorted(r.get("roleId") for r in payload.get("roles", []))
        if status != 200 or roles != ["data-analyst", "data-steward", "namespace-maintainer", "namespace-owner"]:
            c.fail(status=status, roles=roles)
            return
        c.ok(status=200, roles=roles)


@case("C07 domain grant via permissions route")
def c07(admin_token: str, ns_id: str) -> None:
    with Case(
        "C07 POST /namespaces/{id}/grants", "201 grant of data-steward to the steward user; grantId present"
    ) as c:
        status, payload, _ = entry_request(
            "POST",
            f"/namespaces/{ns_id}/grants",
            admin_token,
            {"principalType": "User", "principalId": f"{STEWARD}@example.com", "role": "data-steward"},
        )
        grant = payload.get("grant", {})
        if status != 201 or not grant.get("grantId"):
            c.fail(status=status, body=payload)
            return
        c.ok(status=201, grantId=grant["grantId"], role=grant.get("role"), grantedBy=grant.get("grantedBy"))
        _counter["grant"] = grant["grantId"]


@case("C08 steward read-back")
def c08(steward_token: str, ns_id: str):
    with Case(
        "C08 GET /principals/me/grants", "200; steward sees the domain grant and GET /namespaces resolves the domain"
    ) as c:
        status, payload, _ = entry_request("GET", "/principals/me/grants", steward_token)
        grants = payload.get("grants", [])
        mine = [g for g in grants if g.get("namespaceId") == ns_id and g.get("role") == "data-steward"]
        if status != 200 or not mine:
            c.fail(status=status, grants=[(g.get("namespaceId"), g.get("role")) for g in grants])
            return
        status, lst, _ = entry_request("GET", "/namespaces?maxResults=100", steward_token)
        visible = any(n.get("namespaceId") == ns_id for n in lst.get("namespaces", []))
        if status != 200 or not visible:
            c.fail(status=status, domain_visible=visible)
            return
        c.ok(status=200, self_grants=len(grants), domain_visible=True)


@case("C09 revoke domain grant")
def c09(admin_token: str, ns_id: str, grant_id: str):
    with Case(
        "C09 DELETE /namespaces/{id}/grants/{grantId}", "200 revoke; steward list and self-grants converge to empty"
    ) as c:
        status, payload, _ = entry_request("DELETE", f"/namespaces/{ns_id}/grants/{grant_id}", admin_token)
        if status != 200:
            c.fail(status=status, body=payload)
            return
        steward_token = login(STEWARD)
        status, payload, _ = entry_request("GET", f"/namespaces/{ns_id}/grants", admin_token)
        still = any(g.get("grantId") == grant_id for g in payload.get("grants", []))
        status, mine, _ = entry_request("GET", "/principals/me/grants", steward_token)
        residual = [g for g in mine.get("grants", []) if g.get("namespaceId") == ns_id]
        if status != 200 or still or residual:
            c.fail(revoke_status=status, still_listed=still, residual=residual)
            return
        c.ok(revoked=True, read_back_empty=True)


@case("C10 create rejections")
def c10(admin_token: str):
    with Case(
        "C10 POST /namespaces rejections", "duplicate name 409 Conflict; invalid language 400; missing name 400"
    ) as c:
        dup_status, dup, _ = entry_request(
            "POST",
            "/namespaces",
            admin_token,
            {"name": _counter["alpha"][1], "owner": f"{ADMIN}@example.com", "displayName": "Dup", "language": "en"},
        )
        lang_status, bad_lang, _ = entry_request(
            "POST",
            "/namespaces",
            admin_token,
            {"name": "nni-case-badlang", "owner": f"{ADMIN}@example.com", "language": "nni-invalid"},
        )
        no_status, no_name, _ = entry_request("POST", "/namespaces", admin_token, {"language": "en"})
        checks = {
            "duplicate_409": dup_status == 409,
            "invalid_language_400": lang_status == 400,
            "missing_name_400": no_status == 400,
        }
        if not all(checks.values()):
            c.fail(
                checks=checks,
                duplicate=(dup_status, dup.get("message")),
                language=(lang_status, bad_lang.get("message")),
                missing=(no_status, no_name.get("message")),
            )
            return
        c.ok(duplicate_msg=dup.get("message"), language_msg=bad_lang.get("message"), missing_msg=no_name.get("message"))


@case("C11 unbound operations")
def c11(admin_token: str, ns_id: str):
    with Case(
        "C11 unbound ops", "PUT/DELETE namespace, PATCH status, PUT grants all 403 Missing Authentication Token"
    ) as c:
        cases = {
            "PUT /namespaces/{id}": entry_request("PUT", f"/namespaces/{ns_id}", admin_token, {"displayName": "X"}),
            "DELETE /namespaces/{id}": entry_request("DELETE", f"/namespaces/{ns_id}", admin_token),
            "PATCH status": entry_request("PATCH", f"/namespaces/{ns_id}/status", admin_token, {"status": "ARCHIVED"}),
            "PUT grants": entry_request("PUT", f"/namespaces/{ns_id}/grants", admin_token, {}),
        }
        observed = {k: (s, p.get("message")) for k, (s, p, _h) in cases.items()}
        all_missing = all(
            s == 403 and p.get("message") == "Missing Authentication Token" for s, p, _h in cases.values()
        )
        if not all_missing:
            c.fail(observed=observed)
            return
        c.ok(observed=observed)


@case("C12 authorization semantics")
def c12(admin_token: str, ns_id: str):
    with Case(
        "C12 authorization",
        "no token -> explicit deny; outsider create denied; forged identity"
        " headers ignored; steward cross-domain grant denied",
    ) as c:
        s, p, _ = entry_request("GET", "/roles")
        no_token_message = p.get("message", "")
        no_token_ok = s == 403 and "explicit deny" in no_token_message
        outsider = login(OUTSIDER)
        s, p, _ = entry_request(
            "POST",
            "/namespaces",
            outsider,
            {"name": "nni-case-forbidden", "owner": f"{OUTSIDER}@example.com", "language": "en"},
        )
        outsider_denied = s == 403
        forged = entry_request(
            "GET",
            "/grants",
            outsider,
            headers={
                "X-Coa-Principal": f"{ADMIN}@example.com",
                "X-Coa-Groups": "platform-admins",
                "X-Coa-Email": f"{ADMIN}@example.com",
            },
        )
        forged_ignored = forged[0] == 403
        steward = login(STEWARD)
        s, p, _ = entry_request(
            "POST",
            f"/namespaces/{ns_id}/grants",
            steward,
            {"principalType": "User", "principalId": f"{OUTSIDER}@example.com", "role": "data-analyst"},
        )
        cross_denied = s == 403
        results = {
            "no_token_deny": no_token_ok,
            "no_token_message": no_token_message,
            "outsider_create_denied": outsider_denied,
            "forged_headers_ignored": forged_ignored,
            "cross_domain_grant_denied": cross_denied,
        }
        if not all([no_token_ok, outsider_denied, forged_ignored, cross_denied]):
            c.fail(results=results)
            return
        c.ok(**results)


@case("C13 CORS preflight")
def c13():
    with Case("C13 OPTIONS /namespaces", "200 preflight with native @cors headers, no authorizer involved") as c:
        resp = requests.options(
            f"{ENTRY}/namespaces",
            headers={
                "Origin": WEB_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
            timeout=10,
            proxies={"http": "", "https": ""},
        )
        headers = {k.lower(): v for k, v in resp.headers.items()}
        if resp.status_code != 200 or headers.get("access-control-allow-origin") != WEB_ORIGIN:
            c.fail(status=resp.status_code, allow_origin=headers.get("access-control-allow-origin"))
            return
        c.ok(
            status=200,
            allow_origin=headers.get("access-control-allow-origin"),
            allow_methods=headers.get("access-control-allow-methods"),
        )


@case("C14 platform-grant refusals and token integrity")
def c14(admin_token: str):
    with Case(
        "C14 platform grants",
        "outsider platform grant denied; unknown role 404; non-assignable role 400;"
        " invalid principalType 400; tampered token explicit deny",
    ) as c:
        outsider = login(OUTSIDER)
        s, p, _ = entry_request(
            "POST",
            "/grants",
            outsider,
            {"principalType": "User", "principalId": f"{OUTSIDER}@example.com", "role": "platform-admin"},
        )
        outsider_grant_denied = s == 403
        s, _, _ = entry_request(
            "POST",
            "/grants",
            admin_token,
            {"principalType": "User", "principalId": f"{OUTSIDER}@example.com", "role": "platform-superadmin"},
        )
        unknown_role_404 = s == 404
        s, _, _ = entry_request(
            "POST",
            "/grants",
            admin_token,
            {"principalType": "User", "principalId": f"{OUTSIDER}@example.com", "role": "default"},
        )
        non_assignable_400 = s == 400
        s, p, _ = entry_request(
            "POST",
            "/grants",
            admin_token,
            {"principalType": "Robot", "principalId": f"{OUTSIDER}@example.com", "role": "platform-viewer"},
        )
        invalid_type_400 = s == 400
        tampered = admin_token[:-8] + ("0" * 8 if admin_token[-8:] != "0" * 8 else "1" * 8)
        s, p, _ = entry_request("GET", "/grants", tampered)
        tampered_message = p.get("message", "")
        tampered_deny = s == 403 and "explicit deny" in tampered_message
        # admin-cli issues tokens without the coa-local-api audience the entry
        # accepts, so the request must be denied before any grant lookup.
        other_audience = requests.post(
            f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": ADMIN,
                "password": _resolve_password(),
            },
            timeout=10,
            proxies={"http": "", "https": ""},
        )
        wrong_aud_deny = False
        if other_audience.ok:
            s, p, _ = entry_request("GET", "/roles", other_audience.json()["access_token"])
            wrong_aud_deny = s == 403
        results = {
            "outsider_platform_grant_denied": outsider_grant_denied,
            "unknown_role_404": unknown_role_404,
            "non_assignable_role_400": non_assignable_400,
            "invalid_principal_type_400": invalid_type_400,
            "tampered_token_deny": tampered_deny,
            "tampered_token_message": tampered_message,
            "wrong_audience_deny": wrong_aud_deny,
        }
        if not all(
            [
                outsider_grant_denied,
                unknown_role_404,
                non_assignable_400,
                invalid_type_400,
                tampered_deny,
                wrong_aud_deny,
            ]
        ):
            c.fail(results=results)
            return
        c.ok(**results)


def main() -> None:
    admin_token = login(ADMIN)
    steward_token = login(STEWARD)
    EVIDENCE.joinpath("control-plane-cases.jsonl").write_text("")
    c01(admin_token)
    c02(admin_token)
    c03(admin_token)
    ns_id, ns_name = _counter["alpha"]
    c04(admin_token, ns_id)
    c05(admin_token, ns_id)
    c06(admin_token, ns_id)
    c07(admin_token, ns_id)
    grant_id = _counter["grant"]
    c08(steward_token, ns_id)
    c09(admin_token, ns_id, grant_id)
    c10(admin_token)
    c11(admin_token, ns_id)
    c12(admin_token, ns_id)
    c13()
    c14(admin_token)
    print(f"namespace under test: {ns_id} ({ns_name}); grant exercised: {grant_id}")


if __name__ == "__main__":
    main()
