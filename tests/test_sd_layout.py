"""Keep the SD boot FAT readable by BootROM/SPL FatFs, U-Boot and the A/B initramfs."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("go_sd", Path(__file__).parents[1] / "build-sd.py")
sd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sd)


class BootFat(unittest.TestCase):
    def boot_fat(self, images, names, extra="systemd.show_status=error"):
        copied = []
        mkfs = []

        def run(command, check=False, **kwargs):
            if command[0] == "mcopy":
                copied.append((command[-1], Path(command[-2]).read_bytes()))
            elif command[0] == "mkfs.vfat":
                mkfs.extend(command)
                self.assertEqual(Path(command[-1]).stat().st_size, 128 << 20)
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in (*sd.FIRMWARE, *names):
                (root / name).write_bytes(name.encode())
            with patch.object(sd.subprocess, "run", side_effect=run):
                sd.boot_fat(root / "boot.fat", root, root, images, extra)
            # Only the FAT image stays behind.
            self.assertEqual(sorted(p.name for p in root.iterdir()), sorted((*sd.FIRMWARE, *names, "boot.fat")))
        files = dict(copied)
        self.assertEqual(files["::boot-slot"], b"A\n")
        self.assertIn("::" + sd.INSTALL_MARKER, files)
        self.assertEqual(mkfs[mkfs.index("-h") + 1], str(sd.BOOT_START))
        self.assertEqual(mkfs[mkfs.index("-F") + 1], "32")
        return files

    def test_fat_holds_fit_slot_a_and_asks_to_install_slot_b(self):
        copied = self.boot_fat({"format": "fit", "architecture": "arm64"}, ("boot.itb",))
        self.assertEqual(sorted(copied), sorted([
            "::boot.bin", "::atf.img", "::uboot.bin", "::boot-a.itb", "::boot-slot",
            "::uEnv.txt", "::onekvm/install-b"]))
        self.assertEqual(copied["::boot-a.itb"], b"boot.itb")

    def test_fat_holds_the_capsule_pair_of_the_vendor_u_boot(self):
        copied = self.boot_fat({"architecture": "arm64"}, ("kernel.img", "dtb.img"))
        self.assertEqual(copied["::kernel-a.img"], b"kernel.img")
        self.assertEqual(copied["::dtb-a.img"], b"dtb.img")

    def test_uenv_carries_the_default_arguments_for_u_boot(self):
        copied = self.boot_fat({"format": "fit", "architecture": "arm64"}, ("boot.itb",))
        lines = copied["::uEnv.txt"].decode().splitlines()
        self.assertEqual(lines[-1], "othbootargs=systemd.show_status=error")
        self.assertTrue(all(line.startswith("#") for line in lines[:-1]))
        self.assertLessEqual(len(copied["::uEnv.txt"]), 4096)

    def test_arguments_u_boot_would_ignore_are_rejected(self):
        for extra in ("x" * 1025, "rauc.slot=B", "a onekvm.build-id=x", "tab\there", " lead", "é"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                sd.uenv(extra)
        self.assertIn("othbootargs=quiet loglevel=3\n", sd.uenv("quiet loglevel=3"))
        self.assertTrue(sd.uenv("").endswith("othbootargs=\n"))

    @unittest.skipUnless(shutil.which("mcopy") and (shutil.which("mkfs.vfat") or Path("/usr/sbin/mkfs.vfat").exists()),
                         "needs dosfstools and mtools")
    def test_real_fat_is_fat32_at_the_partition_start(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in (*sd.FIRMWARE, "boot.itb"):
                (root / name).write_bytes(name.encode() * 100)
            sd.boot_fat(root / "boot.fat", root, root, {"format": "fit"}, "systemd.show_status=error")
            data = (root / "boot.fat").read_bytes()
        self.assertEqual(len(data), 128 << 20)
        self.assertEqual(int.from_bytes(data[28:32], "little"), sd.BOOT_START)
        self.assertEqual(int.from_bytes(data[32:36], "little"), sd.BOOT_SECTORS)


class Image(unittest.TestCase):
    def test_the_shared_builder_assembles_the_go_sd_image(self):
        calls = []

        def fat(path, firmware, boot, images, extra):
            path.write_bytes(b"fat")
            calls.append(("fat", extra))

        def run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "sd.img"
            argv = ["build-sd.py", "--firmware", temp, "--boot", temp, "--rootfs", temp + "/root",
                    "--output", str(output), "--image-builder", temp + "/builder.py",
                    "--build-id", "0.2.0-onekvm-nanokvm-go-r30", "--extra-bootargs", "quiet",
                    "--network-policy"]
            with patch.object(sd, "check_inputs", return_value={"format": "fit"}), \
                    patch.object(sd, "boot_fat", side_effect=fat), \
                    patch.object(sd.subprocess, "run", side_effect=run), patch("sys.argv", argv):
                sd.main()
            # The full-size FAT is a temporary input.
            self.assertFalse(Path(str(output) + ".fat").exists())
        self.assertEqual(calls[0], ("fat", "quiet"))
        self.assertEqual(calls[1], [sys.executable, temp + "/builder.py", "--profile", "go-sd",
                                    "--boot", str(output) + ".fat", "--rootfs", temp + "/root",
                                    "--output", str(output), "--build-id", "0.2.0-onekvm-nanokvm-go-r30",
                                    "--network-policy"])

    def test_inputs_must_match_their_manifests(self):
        with tempfile.TemporaryDirectory() as temp:
            firmware, boot = Path(temp) / "firmware", Path(temp) / "boot"
            firmware.mkdir()
            boot.mkdir()
            digests = {}
            for directory, name in ((firmware, n) for n in sd.FIRMWARE):
                (directory / name).write_bytes(name.encode())
                digests[name] = {"sha256": hashlib.sha256(name.encode()).hexdigest()}
            (firmware / "manifest.json").write_text(json.dumps({"architecture": "arm64", **digests}))
            (boot / "boot.itb").write_bytes(b"fit")
            fit = {"format": "fit", "architecture": "arm64",
                   "boot.itb": {"sha256": hashlib.sha256(b"fit").hexdigest()}}
            (boot / "manifest.json").write_text(json.dumps(fit))
            self.assertEqual(sd.check_inputs(firmware, boot), fit)
            (boot / "boot.itb").write_bytes(b"other")
            with self.assertRaises(ValueError):
                sd.check_inputs(firmware, boot)


if __name__ == "__main__":
    unittest.main()
