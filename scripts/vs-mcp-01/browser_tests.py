# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Browser HITL test driver for VS-MCP-01 tasks 4.1 and 4.2.

Run one subcommand per test item; each opens your default browser, waits for
you to act on the Keycloak page, then prints ``PASS``/``FAIL`` with the
reason. The positive flow reuses ``local_client.LocalMcpSession`` machinery;
the negative flows drive the same machinery with one deliberate fault:

- ``success``           4.1 正常浏览器登录 → tools/list + describe_schema
- ``cancel``            4.1 登录中途取消 → 不建立可用身份
- ``redirect-mismatch`` 4.1 回调地址未注册 → Keycloak 拒绝页, 无回调到达
- ``state-mismatch``    4.1 state 异常 → 客户端拒绝回调, 不换码
- ``nonce-mismatch``    4.1 nonce 异常 → 换码后 id_token 校验拒绝
- ``refresh-ok``        4.2 登录后刷新一次 → 前后两次调用各自携带当前令牌
- ``refresh-failure``   4.2 刷新失败 → 凭据清空, 不发送旧令牌
- ``account-switch``    4.2 账号切换 → 旧账号凭据不残留
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import secrets
import sys
import threading
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from local_client import (  # noqa: E402
    CALLBACK_HOST,
    CALLBACK_PATH,
    CALLBACK_PORT,
    LocalMcpSession,
    LoginFailedError,
    RefreshFailedError,
    _b64url,
    _CallbackHandler,
)

ISSUER = "http://127.0.0.1:8081/realms/coa-local-test"
MCP_URL = "http://127.0.0.1:8901/mcp"
RETAIL = "11111111-1111-4111-8111-111111111111"
CLIENT_ID = "coa-local-mcp"

# Set by main(): when true, browser_login only prints the authorization URL
# (AUT0_URL marker) instead of opening the system browser, so an external
# automation browser can drive the login.
NO_OPEN = False


def verdict(name: str, ok: bool, reason: str) -> int:
    print(f"{'PASS' if ok else 'FAIL'} [{name}] {reason}", flush=True)
    return 0 if ok else 1


def wait_callback(timeout_s: float) -> bool:
    deadline = time.time() + timeout_s
    while not _CallbackHandler.code and not _CallbackHandler.error and time.time() < deadline:
        time.sleep(0.2)
    return bool(_CallbackHandler.code or _CallbackHandler.error)


def browser_login(
    *,
    tamper_state: bool = False,
    tamper_nonce: bool = False,
    redirect_uri: str | None = None,
    timeout_s: float = 240.0,
    prompt: str = "在浏览器中完成登录",
) -> tuple[LocalMcpSession, str]:
    """Drive one browser login with an optional deliberate fault.

    Returns (session, note). The session carries usable tokens only when no
    fault fired; callers must call ``session.close()`` afterwards.
    """
    session = LocalMcpSession(issuer=ISSUER, mcp_url=MCP_URL)
    ctx = session.context
    ctx.clear()
    ctx._code_verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(ctx._code_verifier.encode()).digest())
    expected_state = secrets.token_urlsafe(24)
    expected_nonce = secrets.token_urlsafe(24)
    # A deliberate fault makes the client hold an expectation that differs
    # from what the authorization URL carries; its own checks must reject.
    ctx._expected_state = secrets.token_urlsafe(24) if tamper_state else expected_state
    ctx._expected_nonce = secrets.token_urlsafe(24) if tamper_nonce else expected_nonce

    redirect = redirect_uri or f"http://{CALLBACK_HOST}:{CALLBACK_PORT}{CALLBACK_PATH}"
    authorize = f"{ISSUER}/protocol/openid-connect/auth"
    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": redirect,
            "scope": "openid",
            "state": expected_state,
            "nonce": expected_nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    _CallbackHandler.code = ""
    _CallbackHandler.state = ""
    _CallbackHandler.error = ""
    listener = http.server.ThreadingHTTPServer((CALLBACK_HOST, CALLBACK_PORT), _CallbackHandler)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    note = ""
    try:
        auth_url = f"{authorize}?{query}"
        print(prompt, flush=True)
        if NO_OPEN:
            print(f"AUTH_URL: {auth_url}", flush=True)
        else:
            import webbrowser

            webbrowser.open(auth_url)
        arrived = wait_callback(timeout_s)
        if not arrived:
            note = "no callback within timeout — no usable identity established"
        elif _CallbackHandler.error:
            note = f"callback carried error={_CallbackHandler.error}"
        elif _CallbackHandler.state != ctx._expected_state:
            note = "state check rejected the callback (expected != received); no exchange attempted"
        else:
            try:
                session._exchange_code(_CallbackHandler.code, redirect)
                note = "exchange completed; tokens in memory only"
            except (LoginFailedError, RefreshFailedError) as exc:
                note = f"client rejected after exchange: {exc}"
        print(note, flush=True)
        return session, note
    finally:
        listener.shutdown()
        listener.server_close()


def case_success(user: str, namespace: str) -> int:
    session, note = browser_login(prompt=f"[success] 请用 {user} 在浏览器完成登录（将读取零售域）")
    try:
        if not session.context.access_token:
            return verdict("4.1 success", False, note)
        payload = session.run_example(namespace)
        state = payload.get("result", payload).get("state", payload.get("state"))
        return verdict("4.1 success", state == "OK", f"{note}; describe_schema state={state}")
    except (LoginFailedError, RefreshFailedError, Exception) as exc:  # noqa: BLE001
        return verdict("4.1 success", False, f"{note}; call failed: {exc}")
    finally:
        session.close()


def case_cancel() -> int:
    session, note = browser_login(
        prompt="[cancel] 在浏览器登录页点击取消/拒绝，或直接关闭标签页（等脚本结束）",
        timeout_s=120.0,
    )
    leaked = bool(session.context.access_token)
    ok = (not leaked) and ("error" in note or "no callback" in note)
    return verdict("4.1 cancel", ok, f"{note}; tokens_left_in_memory={leaked}")


def case_redirect_mismatch() -> int:
    bad = f"http://{CALLBACK_HOST}:{CALLBACK_PORT + 9997}{CALLBACK_PATH}"
    session, note = browser_login(
        prompt=f"[redirect-mismatch] 浏览器应显示 Keycloak 错误页（redirect_uri={bad} 未注册）；看完即可，无需操作",
        redirect_uri=bad,
        timeout_s=90.0,
    )
    leaked = bool(session.context.access_token)
    ok = (not leaked) and "no callback" in note
    return verdict("4.1 redirect-mismatch", ok, f"{note}; tokens_left_in_memory={leaked}")


def case_state_mismatch() -> int:
    session, note = browser_login(
        prompt="[state-mismatch] 请正常完成登录；客户端故意持错误 state，应拒绝回调", tamper_state=True
    )
    leaked = bool(session.context.access_token)
    ok = "state check rejected" in note and not leaked
    return verdict("4.1 state-mismatch", ok, f"{note}; tokens_left_in_memory={leaked}")


def case_nonce_mismatch() -> int:
    session, note = browser_login(
        prompt="[nonce-mismatch] 请正常完成登录；客户端故意持错误 nonce，应在换码后拒绝", tamper_nonce=True
    )
    leaked = bool(session.context.access_token)
    ok = ("client rejected after exchange" in note) and "nonce" in note and not leaked
    return verdict("4.1 nonce-mismatch", ok, f"{note}; tokens_left_in_memory={leaked}")


def case_refresh_ok(user: str, namespace: str) -> int:
    session, note = browser_login(prompt=f"[refresh-ok] 请用 {user} 完成登录；脚本随后自动刷新一次并再次调用")
    try:
        if not session.context.access_token:
            return verdict("4.2 refresh-ok", False, note)
        first = session.run_example(namespace)
        token_before = session.context.access_token
        refresh_before = session.context.refresh_token
        session.refresh()
        token_after = session.context.access_token
        second = session.run_example(namespace)
        checks = {
            "first_call": first.get("result", first).get("state", first.get("state")) == "OK",
            "second_call": second.get("result", second).get("state", second.get("state")) == "OK",
            "access_token_rotated": bool(token_after) and token_after != token_before,
            "refresh_token_present": bool(session.context.refresh_token),
            "refresh_token_rotated_or_kept": session.context.refresh_token in (refresh_before, None)
            or session.context.refresh_token != refresh_before,
        }
        return verdict("4.2 refresh-ok", all(checks.values()), f"{note}; {json.dumps(checks)}")
    finally:
        session.close()


def case_refresh_failure(user: str, namespace: str) -> int:
    session, note = browser_login(prompt=f"[refresh-failure] 请用 {user} 完成登录；脚本随后注入损坏的刷新令牌")
    try:
        if not session.context.access_token:
            return verdict("4.2 refresh-failure", False, note)
        try:
            session.context.refresh_token = "corrupted-refresh-token"
            session.refresh()
            return verdict("4.2 refresh-failure", False, "refresh unexpectedly succeeded with corrupted token")
        except RefreshFailedError:
            pass
        cleared = not session.context.access_token and not session.context.refresh_token
        stale_sent = False
        try:
            session.run_example(namespace)
            stale_sent = True  # a call succeeded — it must not have
        except RefreshFailedError:
            stale_sent = False  # the bearer provider refused BEFORE sending anything
        except BaseException as exc:  # noqa: BLE001
            # The MCP client runs inside a TaskGroup, so the refusal surfaces
            # as an ExceptionGroup; refused only if EVERY sub-exception is the
            # provider's pre-send refusal.
            subs = getattr(exc, "exceptions", ()) or (exc,)
            refused = bool(subs) and all(
                isinstance(item, RefreshFailedError) or "missing_access_token_for_request" in str(item) for item in subs
            )
            stale_sent = not refused
        return verdict(
            "4.2 refresh-failure",
            cleared and not stale_sent,
            f"{note}; credentials_cleared={cleared}; stale_token_sent={stale_sent}",
        )
    finally:
        session.close()


def case_account_switch(first: str, second: str, namespace: str) -> int:
    session, note = browser_login(
        prompt=f"[account-switch] 请用 {first} 完成登录；脚本关闭会话后将要求 {second} 重新登录"
    )
    try:
        if not session.context.access_token:
            return verdict("4.2 account-switch", False, note)
        first_token = session.context.access_token
        session.close()
        wiped = not session.context.access_token and not session.context.refresh_token
        session2, note2 = browser_login(prompt=f"[account-switch] 现在请用 {second} 登录")
        try:
            if not session2.context.access_token:
                return verdict("4.2 account-switch", False, f"{note}; then {note2}")
            payload = session2.run_example(namespace)
            state = payload.get("result", payload).get("state", payload.get("state"))
            new_token = session2.context.access_token
            ok = wiped and state == "OK" and new_token != first_token
            return verdict(
                "4.2 account-switch",
                ok,
                f"first_session_wiped={wiped}; second_login_state={state}; token_replaced={new_token != first_token}",
            )
        finally:
            session2.close()
    finally:
        session.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "case",
        choices=[
            "success",
            "cancel",
            "redirect-mismatch",
            "state-mismatch",
            "nonce-mismatch",
            "refresh-ok",
            "refresh-failure",
            "account-switch",
        ],
    )
    parser.add_argument("--user", default="alice")
    parser.add_argument("--second-user", default="david")
    parser.add_argument("--namespace", default=RETAIL)
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="print AUTH_URL instead of opening the system browser (for automation)",
    )
    args = parser.parse_args(argv)

    global NO_OPEN
    NO_OPEN = args.no_open

    if args.case == "success":
        return case_success(args.user, args.namespace)
    if args.case == "cancel":
        return case_cancel()
    if args.case == "redirect-mismatch":
        return case_redirect_mismatch()
    if args.case == "state-mismatch":
        return case_state_mismatch()
    if args.case == "nonce-mismatch":
        return case_nonce_mismatch()
    if args.case == "refresh-ok":
        return case_refresh_ok(args.user, args.namespace)
    if args.case == "refresh-failure":
        return case_refresh_failure(args.user, args.namespace)
    return case_account_switch(args.user, args.second_user, args.namespace)


if __name__ == "__main__":
    sys.exit(main())
