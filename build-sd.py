#!/usr/bin/env python3
"""Create a Go A/B SD image from checked boot inputs; never write devices.

512-byte sectors, the slot geometry of the NanoKVM Pro SD (profile go-sd of
the shared storage builder, build-image.py in onekvm-system-lifecycle):

  0       MBR. BootROM and SPL only read its partition table: FatFs takes the
          first FAT partition and loads 0:boot.bin. The boot code area stays zero.
  2048    p1 FAT32 128 MiB, active: SPL, BL31, U-Boot, slot A boot image,
          boot-slot, uEnv.txt and onekvm/install-b
  264192  p2 read-only root A, 128 MiB SquashFS
  526336  p3 read-only root B, 128 MiB
  788480  p4 userdata up to the card end

This script fills the FAT; the shared builder writes the MBR, the used part of
the FAT, root A at p2 (as long as the root image) and the image trailer. The
first boot from slot A grows p2, adds p3 and p4, and copies root A and slot
A's boot images to slot B as onekvm/install-b asks. It never rebuilds the FAT,
which holds the boot chain.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

BOOT_START = 2048
BOOT_SECTORS = 262144
FIRMWARE = ("boot.bin", "atf.img", "uboot.bin")
INSTALL_MARKER = "onekvm/install-b"
# U-Boot appends othbootargs from uEnv.txt to the Linux command line. It
# ignores the whole file when it breaks these rules.
UENV = "uEnv.txt"
EXTRA_ARGS_MAX = 1024
RESERVED_ARGS = ("rauc.slot=", "onekvm.build-id=")


def slot_files(boot_manifest):
    """Boot image -> per-slot FAT name pattern, by the boot manifest's format.

    A mainline U-Boot boots one FIT per slot; the vendor U-Boot boots an Axera
    kernel and DTB capsule pair per slot.
    """
    if boot_manifest.get("format", "capsule") == "fit":
        return {"boot.itb": "boot-%s.itb"}
    return {"kernel.img": "kernel-%s.img", "dtb.img": "dtb-%s.img"}


def check_inputs(firmware, boot):
    manifest = json.loads((firmware / "manifest.json").read_text())
    images = json.loads((boot / "manifest.json").read_text())
    if manifest["architecture"] != "arm64" or images["architecture"] != "arm64":
        raise ValueError("ARM64 firmware and boot images must be paired")
    for directory, name, digest in (
            *((firmware, name, manifest[name]["sha256"]) for name in FIRMWARE),
            *((boot, name, images[name]["sha256"]) for name in slot_files(images))):
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError("boot input identity differs: " + name)
    return images


def uenv(extra_args):
    """uEnv.txt with the default Linux arguments; users edit it on /boot."""
    if (len(extra_args) > EXTRA_ARGS_MAX or extra_args != extra_args.strip() or
            any(not " " <= c <= "~" for c in extra_args) or
            any(reserved in extra_args for reserved in RESERVED_ARGS)):
        raise ValueError("U-Boot would ignore these arguments: %r" % extra_args)
    text = "# Linux arguments added at every boot, at most %d characters.\n" % EXTRA_ARGS_MAX
    return text + "othbootargs=%s\n" % extra_args


def boot_fat(path, firmware, boot, images, extra_args):
    """The whole 128 MiB boot FAT; the image builder keeps its used part."""
    with path.open("wb") as f:
        f.truncate(BOOT_SECTORS * 512)
    # Hidden sectors = partition start, as on factory cards read by BootROM.
    subprocess.run(["mkfs.vfat", "--invariant", "-F", "32", "-h", str(BOOT_START), "-n", "ONEKVMBOOT",
                    str(path)], check=True)
    files = [(firmware / name, name) for name in FIRMWARE]
    files += [(boot / name, pattern % "a") for name, pattern in slot_files(images).items()]
    texts = {
        "boot-slot": "A\n",
        UENV: uenv(extra_args),
        INSTALL_MARKER: "The first boot from slot A copies slot A to slot B.\n",
    }
    for name, text in texts.items():
        source = path.with_name(path.name + "." + Path(name).name)
        source.write_text(text)
        files.append((source, name))
    subprocess.run(["mmd", "-i", str(path), "::onekvm"], check=True)
    for source, name in files:
        subprocess.run(["mcopy", "-i", str(path), str(source), "::" + name], check=True)
    for name in texts:
        path.with_name(path.name + "." + Path(name).name).unlink()
    subprocess.run(["fsck.vfat", "-n", str(path)], check=True, stdout=subprocess.DEVNULL)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("firmware", "boot", "rootfs", "output", "image-builder"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--build-id", required=True)
    p.add_argument("--extra-bootargs", default="systemd.show_status=error",
                   help="othbootargs in uEnv.txt")
    p.add_argument("--verity", action="store_true", help="root image includes a verity tree and FEC")
    p.add_argument("--network-policy", action="store_true",
                   help="the root implements installer network policy v1")
    a = p.parse_args()
    images = check_inputs(a.firmware, a.boot)
    bootfs = a.output.with_name(a.output.name + ".fat")
    boot_fat(bootfs, a.firmware, a.boot, images, a.extra_bootargs)
    try:
        subprocess.run([sys.executable, str(a.image_builder), "--profile", "go-sd", "--boot", str(bootfs),
                        "--rootfs", str(a.rootfs), "--output", str(a.output), "--build-id", a.build_id,
                        *(["--verity"] if a.verity else []),
                        *(["--network-policy"] if a.network_policy else [])], check=True)
    finally:
        bootfs.unlink()


if __name__ == "__main__":
    main()
