# Worker image bootstrap

Run `python scripts/prepare_env.py` in the checkout root. The default package
source is selected by `configs/env_sources.json`. A local image builder can
hold the install lock while unpacking a previous job. Let the lock expire
before preparing the image again. Deleting it can corrupt that job.

The registry endpoint is a loopback proxy attached by the online worker
image. Isolated workers have no registry sidecar. For a refused connection,
use the release cache with `python scripts/prepare_env.py --source offline`.

Each dependency in `vendor/wheels/manifest.json` has a pinned filename and
SHA256 digest. The bootstrap checks the wheel archive and distribution
metadata before writing `build/env_ready.json`. Check the receipt against
the manifest. For a checksum mismatch, request a fresh copy of the wheel from
the release owner and leave the manifest pinned.
