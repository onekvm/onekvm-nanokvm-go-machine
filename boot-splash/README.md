# NanoKVM Go early splash

`onekvm-boot-splash` draws the OneKVM logo on the Go's 240×284 ST7789P3
RGB565 framebuffer. Like the screen service, it draws a 284×240 landscape
canvas rotated 90° into the panel, with the 172-row layout centered
vertically. It draws once and exits, leaving the image visible until Recovery
or the screen service renders its first frame. It does not modify SPL, U-Boot
or kernel boot arguments.

The initramfs loads `fb_st7789p3` and shows `boot` right after arming the
hardware watchdog, before Wi-Fi and NFS. A first-boot installation shows
`install 5` while it writes the slots, then returns to the boot logo.
Recovery shows `recovery` with its instructions. Display failures never stop
the boot.

`error` and `error-saved` show a stopped boot; with `--message TEXT`, `recovery`
and these two show the final log line at the top, above the logo. Long lines
wrap across up to three rows, with an ellipsis if needed. Its printable ASCII
font is embedded in `log-font.h` from onekvm-system-lifecycle. No runtime
fonts are needed.

The artwork and its checked-in `assets.h` are shared with Pro Desk in
onekvm-system-lifecycle. `generate-assets.py` regenerates them with Pillow and
can write the Go U-Boot header. OE and the target use the checked-in artwork.
Artwork is RGB565 run-length encoded in the binary.
`--language en|zh|zh_tw` (before other options) selects the captions; English is
the default.

Build target binaries and images through `onekvm-distro` OE/kas. For development,
`--output FILE.ppm` renders the same logical canvas to a portable preview without
opening a framebuffer. The CLI also accepts `--framebuffer PATH` for a specific
framebuffer; unsupported geometry or pixel formats are rejected.

Run `make test-boot-splash` on the development host to check pixel format
validation, the fbtft compatibility flag, panel orientation, padded strides,
captions in every language and the log text.
For worktrees outside the standard workspace, set `ONEKVM_BOOT_SPLASH_DIR`
to the lifecycle checkout's `boot-splash/` directory.

The NanoKVM Go U-Boot draws the same boot frame on the panel before Linux
starts. `generate-assets.py --uboot-header PATH` writes it in the panel's
native order as `onekvm_go_logo_runs`, the U-Boot source's
`drivers/video/axera/bootlogo/onekvm_go_logo.h`.

## Boot bar

The boot screen carries a progress bar under the caption. Named checkpoints
set it, and the screen service's first frame replaces it. Between checkpoints
`animate` keeps it moving: steadily to 90% of the way to the next checkpoint
over that stage's usual duration, then ever slower, never reaching it. Every
writer only lengthens the fill. Bar updates go through a shared mapping, so the
panel driver resends only the touched rows, and hold an advisory lock on the
framebuffer that full-frame writes take too. `finish` stops the animator and
waits for it to exit; the animator also stops when the bar disappears and after
two minutes. `progress PERCENT|CHECKPOINT` changes nothing unless the panel
shows a boot screen drawn by this program.

The U-Boot artwork includes the empty bar, and `--uboot-header` also writes its
geometry (`ONEKVM_BAR_*`). U-Boot fills 2% once the kernel capsule is read and
4% before it starts Linux, and marks the Linux panel node `onekvm,boot-logo` so
a kernel that knows it keeps the logo instead of resetting the panel. The
initramfs then draws the boot screen at `initramfs`, starts `animate`, which
survives switch_root, and marks `storage` just before switch_root.
`onekvm-boot-progress-*.service` from onekvm-system-lifecycle mark `early` when systemd starts units,
`sysinit` and `basic`; they order only among themselves and never hold up a
target. The screen service marks `screen` when it opens the panel and runs
`finish` before its first frame. The percentages and durations in `boot_stages`
come from three cold boots of a Go from an SD slot.
