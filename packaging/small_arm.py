"""Check that the ARM package also runs on a Raspberry Pi, which knows fewer instructions than a big ARM server.

    python packaging/small_arm.py IMAGE

Needs docker on a 64-bit ARM Linux computer, and qemu-user-static. Reading the screen and listening run on an imitated
Cortex-A72, the processor of a Raspberry Pi 4: a library built for newer ones stops there with an illegal instruction.
A Raspberry Pi 5 can use memory pages of 16 KB, so every library must be laid out for those too.
"""

import subprocess
import sys
import tempfile
import time
from pathlib import Path

from trial import LIMITS, SAID, heard_enough, ok, words_heard

QEMU = "/usr/bin/qemu-aarch64-static"
PAGES = """
import struct, sys
from pathlib import Path
seen, wrong = 0, []
for file in [*Path("/usr/local").rglob("*.so*"), *Path("/usr/lib").rglob("*.so*")]:
    if file.is_symlink() or not file.is_file():
        continue
    data = file.read_bytes()
    if data[:5] != b"\\x7fELF\\x02":
        continue
    start, size, count = struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)
    parts = [struct.unpack_from("<II6Q", data, start + n * size) for n in range(count)]
    seen += 1
    if any(part[0] == 1 and part[7] % 16384 for part in parts):  # a part to load, and how it is lined up
        wrong.append(str(file))
print(seen, *wrong)
"""


def main(image: str) -> None:
    with tempfile.TemporaryDirectory() as made:
        Path(made).chmod(0o777)

        def run(*words: str, imitated: bool = False) -> str:
            pi = ("--volume", f"{QEMU}:/qemu:ro", "--env", "QEMU_CPU=cortex-a72", "--entrypoint", "/qemu") if imitated else ()
            done = subprocess.run(["docker", "run", "--rm", "--network", "none", *LIMITS, "--volume", f"{made}:/videos",
                                   *pi, image, *words], capture_output=True, text=True)
            if done.returncode:
                raise SystemExit(f"FAIL  {words[:4]} ended with {done.returncode}\n{done.stdout[-2000:]}\n{done.stderr[-4000:]}")
            return done.stdout

        seen, *wrong = run("python", "-c", PAGES).split()
        print("\n".join(wrong))
        ok(f"all {seen} libraries can use pages of 16 KB", int(seen) > 100 and not wrong)

        run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=640x480:d=12:r=5",
            "-f", "lavfi", "-i", f"flite=text='{SAID}'",
            "-vf", "drawtext=text='THE HARBOR LIGHT':fontcolor=white:fontsize=48:x=(w-tw)/2:y=(h-th)/2:enable='between(t,4,8)'",
            "-c:v", "mpeg4", "-c:a", "aac", "/videos/made-up.mkv")
        python, worker = "/usr/local/bin/python3.14", ("-m", "mediasleuth.worker")
        began = time.monotonic()
        screen = run(python, *worker, "screen", "/videos/made-up.mkv", imitated=True)
        ok(f"an imitated Raspberry Pi 4 reads the screen, in {time.monotonic() - began:.0f} s", "HARBOR" in screen.upper())
        listen = (python, *worker, "speech", "/videos/made-up.mkv", "/opt/speech", "1")
        print(f"      this computer hears: {words_heard(run(*listen))}")
        began = time.monotonic()
        heard = words_heard(run(*listen, imitated=True))
        print(f"      the imitated one hears: {heard}", flush=True)
        ok(f"and hears what is said, in {time.monotonic() - began:.0f} s", heard_enough(heard))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
