"""Wait for the configured model's first scan before entering SQL Serve."""

import os
import sys
import time

from sdm_connector.sql_serve import build_parser, load_sql_serve_config
from sdm_connector.version_manifest import VersionManifest

args = build_parser().parse_args()
config = load_sql_serve_config(args.config)
versions = VersionManifest(config.version_manifest_path)
print("Waiting for the configured SDM scan contract", flush=True)
while versions.entry(config.namespace_id, config.source_id, config.model_code) is None:
    time.sleep(5)

os.execv(sys.executable, [sys.executable, "-m", "sdm_connector.sql_serve", *sys.argv[1:]])
