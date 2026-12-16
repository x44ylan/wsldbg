# Binary Ninja / WSL2 acceptance check

**Status: pending.** Run on Windows with Binary Ninja Personal 6.0.10601-Stable and the candidate source. Record Binary Ninja's version, the `wsldbg … loaded` line, WSL distro, LLDB version and test result. The previous ZIP does not contain these changes.

Before testing, fully restart Binary Ninja and check the new Log session for `wsldbg 0.1.0 loaded`. On the first LLDB launch, check `LLDB launchCommand:` for `--stdin "/dev/pts/…"` with no `--stdout` or `--stderr` redirects. Click the native Target input field and check for `Target input connected:`. If it stays disconnected, record the widget names and states from `Target input unavailable`.

## Fixture

From the source checkout in WSL, use a new directory and a Windows-backed path with spaces. This requires GCC, Python 3, and LLDB in the distribution. Replace `<username>` with your Windows user folder name.

```bash
work=$(mktemp -d '/mnt/c/Users/<username>/Downloads/wsldbg check.XXXXXX') || exit 1
gcc -g -O0 -fPIE -pie tests/interactive.c -o "$work/interactive test"
sha256sum "$work/interactive test" > "$work/before.sha256"
wslpath -w "$work/interactive test"
lldb --version
```

## Pass criteria

1. Open the printed ELF path in Binary Ninja. Select the matching distro, LLDB, automatic startup and cleanup, port 0, and Stop at entry. Leave path overrides blank. Launch through **Plugins → WSL Debugger → Debug in WSL**.
2. At the stop, verify populated registers and a current instruction. Step one machine instruction and verify the instruction pointer changes. Resume. The native **Target** tab must show `started pid=…` and `Input 1: ` before typing. The prompt deliberately has no newline.
3. Pause while waiting for input. Enter `old line` in Target. Use the native Restart button. Resume from entry. Require a different PID and a fresh `Input 1: ` with no automatic `Accepted 1:`. Input typed in a different file or console must not reach this target.
4. Enter `run 1 with spaces`, an empty line, then `café 雪`. Require exactly one response per line: `Accepted 1: [run 1 with spaces]`, `Accepted 2: []`, `Accepted 3: [café 雪]`, then `Complete` and a normal exit. An echoed line alone is not a pass.
5. Wait for cleanup, then click the debugger toolbar's **Play** button. Require one `Play → Debug in WSL` log line and a new launch. Click Play while paused: require a resume with the same PID and no second launch. Close and reopen Target using **Create Target Console** and verify Enter. Repeat the relaunch immediately after native Stop and again after closing and reopening the debugger sidebar. Confirm that other files retain native Launch, that closing the file clears the WSL choice, and that the original executable path and working directory are restored.
6. Run `sha256sum -c "$work/before.sha256"` in the same WSL shell. Verify the fixture's PIDs and the plugin's listener and helper processes are gone. Compare against the pre-launch process list; do not stop unrelated sessions.

If a check fails, record its number, the current Pause/Resume state, the last Target text, and the `wsldbg` lines in the Log panel. Do not mark the candidate verified until all checks pass on Windows.
