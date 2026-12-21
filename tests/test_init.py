"""Run initramfs functions against the markers the image builder and mkfs write."""
import os
import re
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).parents[1]


def init_function(name):
    lines = (ROOT / "init").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(name + "() "))
    end = lines.index("}" if lines[start].endswith("{") else ")", start)
    return "\n".join(lines[start:end + 1])


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox, as in the initramfs")
class BytesHex(unittest.TestCase):
    def read(self, path, offset, length):
        with tempfile.TemporaryDirectory() as tools:
            # Only the BusyBox hexdump applet: the initramfs od lacks -A/-t/-j/-N.
            os.symlink(shutil.which("busybox"), Path(tools) / "hexdump")
            script = init_function("bytes_hex") + '\nbytes_hex "$1" "$2" "$3"\n'
            return subprocess.run([shutil.which("busybox"), "sh", "-c", script, "sh", str(path), str(offset), str(length)],
                                  env={"PATH": tools}, capture_output=True, text=True, check=True).stdout

    def test_reads_disk_id_and_superblock_magics(self):
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "disk"
            data = bytearray(4096)
            # Disk ID 0x4f4b5647 of the go-sd profile, little-endian at 440.
            struct.pack_into("<IH", data, 440, 0x4F4B5647, 0)
            data[510:512] = b"\x55\xaa"
            image.write_bytes(data)
            self.assertEqual(self.read(image, 440, 4), "47564b4f")
            struct.pack_into("<I", data, 1024, 0xF2F52010)
            struct.pack_into("<H", data, 1080, 0xEF53)
            image.write_bytes(data)
            self.assertEqual(self.read(image, 1024, 4), "1020f5f2")
            self.assertEqual(self.read(image, 1080, 2), "53ef")


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox, as in the initramfs")
class SlotRootMount(unittest.TestCase):
    def test_selects_the_read_only_mount_type(self):
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "slot.img"
            tools = Path(temp) / "tools"
            tools.mkdir()
            os.symlink(shutil.which("busybox"), tools / "hexdump")
            script = "\n".join((init_function("bytes_hex"), init_function("mount_slot_root"),
                                'mount() { printf "%s\n" "$*"; }', 'mount_slot_root "$1"'))
            for fstype, data in (("squashfs", b"hsqs"),
                                 ("erofs", bytes(1024) + b"\xe2\xe1\xf5\xe0"),
                                 (None, bytes(2048))):
                with self.subTest(fstype=fstype):
                    image.write_bytes(data)
                    result = subprocess.run([shutil.which("busybox"), "sh", "-c", script, "sh", str(image)],
                                            env={"PATH": str(tools)}, capture_output=True, text=True)
                    if fstype is None:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(result.stdout, "")
                    else:
                        self.assertEqual(result.returncode, 0)
                        self.assertEqual(result.stdout, f"-t {fstype} -o ro {image} /rofs\n")


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox, as in the initramfs")
class FirstBootInstall(unittest.TestCase):
    """install_slot_b on files: the boot FAT replaced by a temporary directory.

    Root B is copied by onekvm_carrier_copy_root_b from onekvm-system-lifecycle,
    tested there; here it only succeeds or fails.
    """

    def run_init(self, temp, function, root_b_copied=True):
        tools = Path(temp) / "tools"
        tools.mkdir(exist_ok=True)
        for applet in ("cp", "mv", "rm", "sha256sum", "sync"):
            if not (tools / applet).exists():
                os.symlink(shutil.which("busybox"), tools / applet)
        body = init_function(function)
        for device, variable in (("/boot-config", "$BOOT"), ("/proc/sys/vm/drop_caches", "$DROP")):
            body = body.replace(device, variable)
        script = "\n".join((body, "onekvm_storage_select() { :; }",
                            "onekvm_carrier_copy_root_b() { echo copied >>\"$BOOT/../root-b\"; return $COPY; }",
                            "mount() { :; }", function))
        env = {"PATH": str(tools), "BOOT": str(Path(temp) / "boot"), "DROP": str(Path(temp) / "drop"),
               "COPY": "0" if root_b_copied else "1"}
        return subprocess.run([shutil.which("busybox"), "sh", "-c", script], env=env,
                              capture_output=True, text=True).returncode

    def card(self, temp, boot_files=()):
        boot = Path(temp) / "boot"
        (boot / "onekvm").mkdir(parents=True)
        (boot / "onekvm" / "install-b").write_text("install\n")
        for name, data in dict(boot_files).items():
            (boot / name).write_bytes(data)
        return boot

    def test_copies_slot_a_fit_into_slot_b_then_clears_the_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            fit = os.urandom(100000)
            boot = self.card(temp, boot_files={"boot-a.itb": fit})
            self.assertEqual(self.run_init(temp, "install_slot_b"), 0)
            self.assertEqual(Path(temp, "root-b").read_text(), "copied\n")
            self.assertEqual((boot / "boot-b.itb").read_bytes(), fit)
            self.assertFalse((boot / "onekvm" / "install-b").exists())
            self.assertEqual(sorted(p.name for p in boot.iterdir()), ["boot-a.itb", "boot-b.itb", "onekvm"])
            self.assertEqual(Path(temp, "drop").read_text(), "3\n")

    def test_copies_the_capsule_pair_of_the_vendor_u_boot(self):
        with tempfile.TemporaryDirectory() as temp:
            boot = self.card(temp, boot_files={"kernel-a.img": b"kernel", "dtb-a.img": b"dtb"})
            self.assertEqual(self.run_init(temp, "install_slot_b"), 0)
            self.assertEqual((boot / "kernel-b.img").read_bytes(), b"kernel")
            self.assertEqual((boot / "dtb-b.img").read_bytes(), b"dtb")
            self.assertFalse((boot / "boot-b.itb").exists())
            self.assertFalse((boot / "onekvm" / "install-b").exists())

    def test_slot_b_gets_no_boot_image_without_a_verified_root_b(self):
        with tempfile.TemporaryDirectory() as temp:
            boot = self.card(temp, boot_files={"boot-a.itb": b"fit"})
            self.assertNotEqual(self.run_init(temp, "install_slot_b", root_b_copied=False), 0)
            self.assertEqual(sorted(p.name for p in boot.iterdir()), ["boot-a.itb", "onekvm"])
            self.assertTrue((boot / "onekvm" / "install-b").exists())


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox, as in the initramfs")
class StartupFailure(unittest.TestCase):
    def run_startup(self, missing, arm_watchdog):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            busybox = shutil.which("busybox")
            for library in ("storage-layout.sh", "carrier-expand.sh"):
                if library != missing:
                    (work / library).write_text(":\n")
            (work / "pid").write_text("123\n")
            reboot = work / "reboot"
            reboot.write_text(f"#!{busybox} sh\nprintf 'reboot %s\\n' \"$*\"\nexit 42\n")
            reboot.chmod(0o755)
            init = (ROOT / "init").read_text()
            startup = init[init.index("# Returns once the timer is armed"):init.index("# The logo stays")]
            startup = (startup.replace("/usr/libexec/onekvm/onekvm-go-watchdog", "arm_watchdog")
                       .replace("/run/onekvm/boot-watchdog.pid", str(work / "pid"))
                       .replace("/usr/lib/onekvm/", f"{work}/"))
            script = "\n".join((init_function("fail"),
                                f"arm_watchdog() {{ return {0 if arm_watchdog else 1}; }}",
                                'kill() { printf "kill %s\n" "$*"; }',
                                "sleep() { exit 43; }", startup))
            return subprocess.run([busybox, "sh", "-c", script], env={"PATH": temp},
                                  capture_output=True, text=True, timeout=5)

    def test_missing_library_stops_the_watchdog_feeder(self):
        for library in ("storage-layout.sh", "carrier-expand.sh"):
            with self.subTest(library=library):
                result = self.run_startup(library, arm_watchdog=True)
                self.assertEqual(result.returncode, 43)
                self.assertIn("kill -KILL 123", result.stdout)
                self.assertIn(f"/{library}; waiting for hardware watchdog reset", result.stdout)

    def test_watchdog_failure_calls_forced_reboot(self):
        result = self.run_startup("storage-layout.sh", arm_watchdog=False)
        self.assertEqual(result.returncode, 42)
        self.assertIn("watchdog could not be armed; restarting", result.stdout)
        self.assertIn("reboot -f", result.stdout)


class InitramfsBusyBox(unittest.TestCase):
    """The initramfs BusyBox (OE defconfig) lacks options a host BusyBox has."""

    def test_init_uses_only_the_dd_operands_and_head_options_it_has(self):
        text = (ROOT / "init").read_text()
        for command in re.findall(r"\bdd ([^|;\n]*)", text):
            for operand in re.findall(r"\b(\w+)=", command):
                self.assertIn(operand, ("if", "of", "bs", "count", "skip", "seek"), command)
        self.assertNotRegex(text, r"\bhead -c")


@unittest.skipUnless(shutil.which("busybox"), "needs BusyBox")
class ProtectedSlot(unittest.TestCase):
    def test_only_mount_verified_device(self):
        with tempfile.TemporaryDirectory() as work:
            tools = Path(work)
            os.symlink(shutil.which("busybox"), tools / "hexdump")
            device = tools / "verified"
            device.write_bytes(b"hsqs")
            raw = tools / "raw"
            raw.write_bytes(b"hsqs")
            mapper = tools / "onekvm-root-verity"
            mapper.write_text('#!/bin/sh\n[ "$1" = open ] && [ "$OK" = 1 ] || exit 1\necho "$VERIFIED"\n')
            mapper.chmod(0o755)
            script = "\n".join((init_function("bytes_hex"), init_function("mount_slot_root"),
                                'mount() { echo "$*"; }', 'mount_slot_root "$1"'))
            for ok in ("0", "1"):
                result = subprocess.run([shutil.which("busybox"), "sh", "-c", script, "sh", str(raw)],
                                        env={"PATH": work, "OK": ok, "VERIFIED": str(device)},
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, ok == "1", result.stderr)
                self.assertEqual(result.stdout.strip(), f"-t squashfs -o ro {device} /rofs" if ok == "1" else "")


if __name__ == "__main__":
    unittest.main()
