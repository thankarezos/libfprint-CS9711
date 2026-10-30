# Try the patched library without replacing the Arch package

These fixes add SIGFM print equality, independent image/print ownership, and
probe validation. They keep the current matcher, 0.75 ratio, serialized format,
and CS9711 threshold of 40. Existing enrollments remain usable.

## Build

From the repository root, with the development dependencies installed:

```sh
meson setup build-local --prefix=/opt/libfprint-cs9711-test --libdir=lib \
  -Ddrivers=cs9711,virtual_image -Ddoc=false -Dgtk-examples=false \
  -Dinstalled-tests=false
meson compile -C build-local -j 4
meson test -C build-local --print-errorlogs
```

The build supports OpenCV 4 and falls back to OpenCV 5. The virtual driver is
included for tests. If `build-local` is already configured, skip `meson setup`.

## Temporary fprintd trial

The commands below are manual installation steps; building does not execute
them. Copy just the shared library to a root-owned directory. This leaves
pacman's files in `/usr/lib` untouched. Do not run `sudo meson install`.

```sh
sudo install -d -m 0755 /opt/libfprint-cs9711-test/lib
sudo install -m 0755 build-local/libfprint/libfprint-2.so.2.0.0 \
  /opt/libfprint-cs9711-test/lib/libfprint-2.so.2
sudo systemctl edit --runtime --drop-in=cs9711-test.conf fprintd.service
```

In the editor, put this in the editable section, then save and exit:

```ini
[Service]
Environment="LD_LIBRARY_PATH=/opt/libfprint-cs9711-test/lib"
```

Then restart and test:

```sh
sudo systemctl restart fprintd.service
fprintd-verify
```

Try the enrolled finger in several positions, then several unenrolled fingers.
There is no need to delete your existing enrollments for this change.

To confirm the actual library loaded, run this while fprintd is running
(the daemon can exit after an idle timeout):

```sh
sudo sh -c 'pid=$(systemctl show -p MainPID --value fprintd.service); grep libfprint /proc/"$pid"/maps'
```

The output should contain `/opt/libfprint-cs9711-test/lib/libfprint-2.so.2`.

## Benchmark

To see which library fprintd actually has loaded, run immediately after a
verification (before the idle daemon exits):

```sh
python scripts/benchmark-fingerprint.py status --sudo --start
```

`--start` starts the daemon first, avoiding its idle-exit timeout; it does not
restart an already-running daemon. This shows the mapped library path, its on-disk SHA256, and whether that file
matches this checkout's `build-local` library. The configured service environment
is shown separately; it is not treated as evidence that the library is loaded.
`--sudo` only elevates the read of `/proc/PID/maps`. Add `--sudo-status` to a
benchmark `run` to enable that read there too. Runs display status at startup, after the first trial, and when the library
changes; they check and save status after every trial in `trial-NNNN-library.json` beside each trial log.

Run from the repository root as your normal user. Set `--finger` to an existing
enrollment and `--wrong-fingers` to the physical fingers you will use for
negative trials. The command always verifies against the selected enrollment,
including during negative trials.

With the packaged library active:

```sh
python scripts/benchmark-fingerprint.py run \
  --label baseline --finger right-index-finger \
  --wrong-fingers left-index-finger left-middle-finger \
  --output benchmark-results/baseline
```

Activate the patched library using the runtime override above, then repeat with
the same enrollment, finger choices and conditions:

```sh
python scripts/benchmark-fingerprint.py run \
  --label patched --finger right-index-finger \
  --wrong-fingers left-index-finger left-middle-finger \
  --output benchmark-results/patched
python scripts/benchmark-fingerprint.py compare \
  benchmark-results/baseline benchmark-results/patched
```

The script does not switch libraries; `--label` only names the run. Confirm the
loaded library using `/proc` as shown above. If the patched version is already
active, collect its run first, roll back, then collect the baseline run.

Defaults are 50 genuine and 50 impostor sessions with a 30-second timeout per
session. Use `--genuine 5 --impostor 5` for a quick trial. Genuine sessions are grouped into normal, slightly shifted, and slightly rotated
blocks (30, 10, and 10 touches for the default 50). Impostor sessions are grouped
by physical finger (25 per finger when two wrong fingers are supplied). Full
instructions appear once per block; each repeat has a short progress prompt. Lift your
finger between sessions. Enter starts the next session; `q` or Ctrl+C ends the
run and keeps recorded results. Output directories must be new.

Each directory contains `metadata.json`, `trials.csv`, `summary.json`, and the
CLI output in `trial-*.log`. No fingerprint images or templates are collected.
An error stops the run so setup failures do not consume the entire schedule.
Timeouts and interruptions remain separate from completed match decisions.

False rejects are genuine nonmatches divided by completed genuine decisions;
false accepts are impostor matches divided by completed impostor decisions.
Retry events, timeouts and errors are reported separately. Timing measures the
whole verification session, including startup, human placement and retries;
it is not matcher CPU time. A small personal trial does not establish a
security-grade false-accept rate. These correctness fixes should preserve
recognition accuracy; use this benchmark to check for regressions and failures.

Run the script's hardware-free checks with:

```sh
PYTHONDONTWRITEBYTECODE=1 python tests/test-benchmark-fingerprint.py
```

## Roll back

Rebooting removes the runtime override automatically. To roll back immediately:

```sh
sudo rm /run/systemd/system/fprintd.service.d/cs9711-test.conf
sudo systemctl daemon-reload
sudo systemctl restart fprintd.service
```

The unused library under `/opt` can stay for later testing. This approach relies
on systemd's runtime drop-ins:
https://www.freedesktop.org/software/systemd/man/latest/systemctl.html#edit%20UNIT%E2%80%A6
