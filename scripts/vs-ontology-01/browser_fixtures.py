"""为浏览器实测生成预签名 fixture（task 1.8 / 5.5 前置）。

生成一组真实条件写预签名 PUT（IfNoneMatch="*" 进签名）：
- fresh key（600s）→ 浏览器 PUT 应 200，重复 PUT 412
- stale key（1s，生成即过期）→ 浏览器 PUT 应 403
- plain key（无条件写，600s）→ 对照：覆盖会成功

输出 packages/web-app/tests/vs-ontology-01/s3-fixtures.json（含 endpoint/origin，
不含任何 secret——预签名 URL 本身是临时凭据，测试结束即失效）。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boto3  # noqa: E402
from botocore.client import Config  # noqa: E402
from s3_env import BUCKET, UPLOAD_AK, UPLOAD_SK  # noqa: E402


def main() -> int:
    run_id = sys.argv[1] if len(sys.argv) > 1 else "s3-a-20261221"
    root = Path.home() / ".vs-onto01-evidence" / run_id
    env = json.loads((root / "s3-env.json").read_text())
    endpoint = env["endpoint"]
    origin = env["allowed_origin"]
    assert "127.0.0.1" in endpoint, endpoint
    ts = str(int(time.time() * 1000))

    def client() -> Any:
        return boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name="us-east-1",
            aws_access_key_id=UPLOAD_AK,
            aws_secret_access_key=UPLOAD_SK,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    s3 = client()

    def presign(key: str, expires: int) -> str:
        return s3.generate_presigned_url(
            "put_object",
            Params={"Bucket": BUCKET, "Key": key, "IfNoneMatch": "*"},
            ExpiresIn=expires,
        )

    def presign_plain(key: str, expires: int) -> str:
        return s3.generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=expires)

    fixtures = {
        "endpoint": endpoint,
        "origin": origin,
        "generated_at": ts,
        "fresh_url": presign(f"{BUCKET}/ns-uuid-browser/{ts}/browser.ttl", 600),
        "fresh_key": f"{BUCKET}/ns-uuid-browser/{ts}/browser.ttl",
        "plain_url": presign_plain(f"{BUCKET}/ns-uuid-browser/{ts}/plain.ttl", 600),
        "plain_key": f"{BUCKET}/ns-uuid-browser/{ts}/plain.ttl",
        # 过期 URL 立即生成，等 Playwright 启动后必已过期
        "stale_url": presign(f"{BUCKET}/ns-uuid-browser/{ts}/stale.ttl", 1),
    }
    out = Path(__file__).resolve().parents[2] / "packages/web-app/tests/vs-ontology-01/s3-fixtures.json"
    out.write_text(json.dumps(fixtures, indent=1))
    print(f"fixtures -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
