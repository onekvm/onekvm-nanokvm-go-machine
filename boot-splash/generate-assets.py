#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Regenerate the shared Linux artwork and optionally the panel's U-Boot header."""

import argparse
import os
from pathlib import Path
import sys

from PIL import Image

HERE = Path(__file__).resolve().parent
SHARED = HERE.parents[1] / "onekvm-system-lifecycle" / "boot-splash"
sys.path.insert(0, os.environ.get("ONEKVM_BOOT_SPLASH_DIR", str(SHARED)))

from generate_assets import build_assets, write_assets, write_uboot_header


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uboot-header", type=Path)
    args = parser.parse_args()
    images = build_assets()
    write_assets(images)
    if args.uboot_header:
        write_uboot_header(
            args.uboot_header, images,
            size=(284, 240),
            rotation=Image.Transpose.ROTATE_270,
            source="onekvm-nanokvm-go-machine/boot-splash/generate-assets.py",
            panel_description="Boot bar on the 284x240 canvas (native panel row x, column 239 - y).",
            symbol="onekvm_go_logo_runs",
        )


if __name__ == "__main__":
    main()
