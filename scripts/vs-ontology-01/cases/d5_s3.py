"""VS-ONTOLOGY-01 task 1.8 — D5: S3 兼容候选实测（SeaweedFS S3）。

覆盖 design 第 5 节要点：
- 签名 PUT 绑定 If-None-Match: *（条件写），覆盖 = 412/409 拒绝
- 无条件写覆盖对照（证明为什么必须绑定条件头）
- Content-Type 未签名行为、过期、篡改（改键）、并发同键恰一成功
- 精确 Origin 预检（服务端执行 OPTIONS）、陌生 Origin 拒绝
- 专用凭据最小权限（uploader 仅本桶可写）
- 重启读回（weed 数据目录持久）

证据输出到 ~/.vs-onto01-evidence/<run>/d5_s3-evidence.jsonl
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import boto3
import requests
from botocore.client import Config
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Evidence  # noqa: E402

RUN = os.environ.get("RUN_ID", "s3-a-20261221")
EVID_ROOT = Path.home() / ".vs-onto01-evidence" / RUN
ENV = json.loads((EVID_ROOT / "s3-env.json").read_text())

ENDPOINT = ENV["endpoint"]
BUCKET = ENV["bucket"]
ORIGIN = ENV["allowed_origin"]
ADMIN_AK = ENV["admin_access_key"]
ADMIN_SECRET = "onto01-admin-secret"
UPLOAD_AK = ENV["upload_access_key"]
UPLOAD_SK = ENV["upload_secret"]


def client(ak: str, sk: str) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id=ak,
        aws_secret_access_key=sk,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def is_loopback(url: str) -> bool:
    host = urlsplit(url).hostname
    return host in ("127.0.0.1", "localhost", "::1")


def key(upload_id: str, name: str) -> str:
    """原生结构 ontology-uploads/{UUID}/{uploadId}/{filename}"""
    return f"{BUCKET}/ns-uuid-demo/{upload_id}/{name}"


def main() -> int:
    ev = Evidence("d5_s3")
    ev.record(
        "env",
        "端点仅回环且为专用端口",
        {"endpoint": ENDPOINT},
        is_loopback(ENDPOINT) and ":18333" in ENDPOINT,
    )

    admin = client(ADMIN_AK, ADMIN_SECRET)
    upload = client(UPLOAD_AK, UPLOAD_SK)

    # ---------- setup：建桶 + CORS（幂等） ----------
    try:
        admin.head_bucket(Bucket=BUCKET)
    except ClientError:
        admin.create_bucket(Bucket=BUCKET)
    admin.put_bucket_cors(
        Bucket=BUCKET,
        CORSConfiguration={
            "CORSRules": [
                {
                    "AllowedOrigins": [ORIGIN],
                    "AllowedMethods": ["PUT", "GET"],
                    "AllowedHeaders": ["if-none-match", "content-type"],
                    "ExposeHeaders": ["ETag"],
                }
            ]
        },
    )
    ev.record("setup", "私有桶与 CORS 规则就绪", {"bucket": BUCKET, "origin": ORIGIN}, True)

    ttl_body = b"@prefix : <http://example.org/> . :s :p :o .\n"
    ts = str(int(time.time() * 1000))  # 轮内唯一前缀，避免跨运行键残留

    # ---------- 1. 无条件写覆盖对照 ----------
    k_plain = key(f"t-plain-{ts}", "plain.ttl")
    upload.put_object(Bucket=BUCKET, Key=k_plain, Body=b"v1")
    upload.put_object(Bucket=BUCKET, Key=k_plain, Body=b"v2-overwritten")
    got = upload.get_object(Bucket=BUCKET, Key=k_plain)["Body"].read()
    ev.require(
        "无条件写覆盖对照",
        "不带 If-None-Match 的 put_object 第二次覆盖第一次（证明必须绑定条件头）",
        got == b"v2-overwritten",
        {"final": got.decode(errors="replace")},
    )

    # ---------- 2. 条件写：首写成功、重复拒绝 ----------
    k_cond = key(f"t-cond-{ts}", "cond.ttl")
    url = admin.generate_presigned_url(
        "put_object",
        Params={"Bucket": BUCKET, "Key": k_cond, "IfNoneMatch": "*"},
        ExpiresIn=600,
    )
    r1 = requests.put(url, data=ttl_body, headers={"Content-Type": "text/turtle", "If-None-Match": "*"}, timeout=15)
    ev.require(
        "条件写首次 PUT",
        "200 且 ETag 返回",
        r1.status_code == 200,
        {"status": r1.status_code, "etag": r1.headers.get("ETag")},
    )
    r2 = requests.put(
        url, data=b"evil-overwrite", headers={"Content-Type": "text/turtle", "If-None-Match": "*"}, timeout=15
    )
    ev.require(
        "条件写重复 PUT 拒绝",
        "409 或 412，非 2xx；对象未被覆盖",
        r2.status_code in (409, 412),
        {"status": r2.status_code},
    )
    back = upload.get_object(Bucket=BUCKET, Key=k_cond)["Body"].read()
    ev.require("重复 PUT 后对象未变", "仍是首写内容", back == ttl_body, {"sha": back[:20].decode(errors="replace")})

    # boto3 层 IfNoneMatch 竞争确认（head 后 put_if_absent 语义由服务端裁决）
    try:
        admin.put_object(Bucket=BUCKET, Key=k_cond, IfNoneMatch="*", Body=b"x")
        cond_code = 200
    except ClientError as e:
        cond_code = int(e.response["ResponseMetadata"]["HTTPStatusCode"])
    ev.require("boto3 IfNoneMatch=* 二次写入被拒", "非 200", cond_code != 200, {"code": cond_code})

    # ---------- 3. Content-Type 未签名 ----------
    k_ct = key(f"t-ct-{ts}", "ct.ttl")
    url_ct = admin.generate_presigned_url(
        "put_object", Params={"Bucket": BUCKET, "Key": k_ct, "IfNoneMatch": "*"}, ExpiresIn=600
    )
    a = requests.put(url_ct, data=b"x", headers={"Content-Type": "text/turtle", "If-None-Match": "*"}, timeout=15)
    k_ct2 = key(f"t-ct-{ts}", "ct2.ttl")
    url_ct2 = admin.generate_presigned_url(
        "put_object", Params={"Bucket": BUCKET, "Key": k_ct2, "IfNoneMatch": "*"}, ExpiresIn=600
    )
    b_ = requests.put(
        url_ct2, data=b"x", headers={"Content-Type": "application/n-quads", "If-None-Match": "*"}, timeout=15
    )
    ev.require(
        "Content-Type 未签名（任意值可用，与原生 presign 契约一致）",
        "text/turtle 与 application/n-quads 均 200",
        a.status_code == 200 and b_.status_code == 200,
        {"turtle": a.status_code, "nquads": b_.status_code},
    )

    # ---------- 4. 过期 ----------
    k_exp = key(f"t-exp-{ts}", "exp.ttl")
    url_exp = admin.generate_presigned_url(
        "put_object", Params={"Bucket": BUCKET, "Key": k_exp, "IfNoneMatch": "*"}, ExpiresIn=1
    )
    time.sleep(2.5)
    re_ = requests.put(url_exp, data=b"x", timeout=15)
    ev.require(
        "过期签名拒绝", "403", re_.status_code == 403, {"status": re_.status_code, "code": re_.headers.get("x-amz-err")}
    )

    # ---------- 5. 篡改（换键） ----------
    k_sig = key("t-tamper", "signed-key.ttl")
    k_other = key("t-tamper", "other-key.ttl")
    url_sig = admin.generate_presigned_url(
        "put_object", Params={"Bucket": BUCKET, "Key": k_sig, "IfNoneMatch": "*"}, ExpiresIn=600
    )
    tampered = url_sig.replace("signed-key.ttl", "other-key.ttl")
    rt = requests.put(tampered, data=b"x", headers={"If-None-Match": "*"}, timeout=15)
    ev.require("换键篡改拒绝", "403 且 other-key 无对象", rt.status_code == 403, {"status": rt.status_code})
    other_exists = True
    try:
        upload.head_object(Bucket=BUCKET, Key=k_other)
    except ClientError:
        other_exists = False
    ev.require("换键后目标键无对象", "404/不存在", not other_exists, {})

    # ---------- 6. 并发同键恰一成功 ----------
    k_race = key(f"t-race-{ts}", "race.ttl")
    url_race = admin.generate_presigned_url(
        "put_object", Params={"Bucket": BUCKET, "Key": k_race, "IfNoneMatch": "*"}, ExpiresIn=600
    )

    def put(i: int):
        return requests.put(url_race, data=f"body-{i}".encode(), headers={"If-None-Match": "*"}, timeout=15).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(put, [1, 2]))
    ev.require(
        "并发同键恰一成功",
        "状态码恰一 200，另一为 409/412",
        sorted(codes) == [200, 409] or sorted(codes) == [200, 412],
        {"codes": codes},
    )

    # ---------- 7. CORS 预检（服务端执行 OPTIONS） ----------
    pre = requests.options(
        f"{ENDPOINT}/{BUCKET}/{key('t-cors', 'cors.ttl')}",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "if-none-match, content-type",
        },
        timeout=15,
    )
    acao = pre.headers.get("Access-Control-Allow-Origin")
    acam = pre.headers.get("Access-Control-Allow-Methods", "")
    ev.require(
        "精确 Origin 预检通过",
        "200 + ACAO 回显 + Allow-Methods 含 PUT",
        pre.status_code == 200 and acao == ORIGIN and "PUT" in acam.upper(),
        {"status": pre.status_code, "acao": acao, "acam": acam},
    )
    pre_bad = requests.options(
        f"{ENDPOINT}/{BUCKET}/{key('t-cors', 'cors.ttl')}",
        headers={
            "Origin": "http://evil.example.com:9999",
            "Access-Control-Request-Method": "PUT",
        },
        timeout=15,
    )
    acao_bad = pre_bad.headers.get("Access-Control-Allow-Origin")
    ev.require(
        "陌生 Origin 预检不通过",
        "无 ACAO 头（浏览器将拦截后续请求）",
        not acao_bad,
        {"status": pre_bad.status_code, "acao": acao_bad},
    )

    # ---------- 8. 专用凭据最小权限 ----------
    other_bucket = "not-allowed-bucket"
    try:
        admin.head_bucket(Bucket=other_bucket)
    except ClientError:
        admin.create_bucket(Bucket=other_bucket)
    try:
        upload.put_object(Bucket=other_bucket, Key="x", Body=b"x")
        denied = False
    except ClientError as e:
        denied = int(e.response["ResponseMetadata"]["HTTPStatusCode"]) == 403
    ev.require("上传凭据越权其他桶被拒", "403", denied, {})

    # ---------- 9. 重启读回由 run_s3.py 编排（phase=readback） ----------
    if os.environ.get("PHASE") == "write":
        (EVID_ROOT / "d5-expected.json").write_text(
            json.dumps({"cond_key": k_cond, "cond_body_b64": ttl_body.hex(), "plain_key": k_plain}, indent=1)
        )
    ev.record("done", "write 阶段完成", {"phase": os.environ.get("PHASE", "write")}, True)
    return 0 if ev.counts["fail"] == 0 else 1


def readback() -> int:
    ev = Evidence("d5_s3")
    admin = client(ADMIN_AK, ADMIN_SECRET)
    expected = json.loads((EVID_ROOT / "d5-expected.json").read_text())
    k_cond = expected["cond_key"]
    body = bytes.fromhex(expected["cond_body_b64"])
    back = admin.get_object(Bucket=BUCKET, Key=k_cond)["Body"].read()
    ev.require("重启后条件写对象读回一致", "内容逐字节一致", back == body, {"len": len(back)})
    got = admin.get_object(Bucket=BUCKET, Key=expected["plain_key"])["Body"].read()
    ev.require("重启后覆盖对照对象读回一致", "v2-overwritten", got == b"v2-overwritten", {"len": len(got)})
    return 0 if ev.counts["fail"] == 0 else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="write", choices=["write", "readback"])
    args = ap.parse_args()
    fn = readback if args.phase == "readback" else main
    raise SystemExit(fn())
