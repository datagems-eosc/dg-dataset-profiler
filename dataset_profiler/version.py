"""The running release, baked into the images at build time.

The release workflow passes the tag (e.g. ``v1.0.0``) as the ``APP_VERSION``
build argument. Local runs report ``dev``.
"""

import os

APP_VERSION = os.getenv("APP_VERSION") or "dev"
