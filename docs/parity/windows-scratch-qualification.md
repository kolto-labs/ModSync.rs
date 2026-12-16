# Native Windows scratch cleanup qualification

Status: implemented, not executed on Windows. Native acceptance remains unverified.

The `Native Windows scratch cleanup qualification` workflow builds the exact
qualification branch push or manually selected source with the normal locked, headless production CLI command.
It does not run Rust tests, create a Rust harness, publish a release, or qualify
the release-profile binary. Debug-only Windows stderr events observe the existing
`TempDirGuard` retry and successful `remove_dir_all` after retry. The retry limits,
error selection and 50/100/200/400 ms sleeps are unchanged. A NotFound return does
not emit the successful-removal event.

The Python probe reuses the archive and guide writers from `shared_source_gate`.
It supplies authored SHA-256, magnet and torrent metadata, isolated settings and
TEMP/TMP roots, one controlled peer, a loopback tracker address, no proxies and no
tracker-list downloads. Production still enables DHT, so the probe requires all
Windows Firewall profiles enabled and installs program-specific inbound and
outbound block rules covering all non-loopback IPv4 and all IPv6 addresses. Rules
are checked in ActiveStore and removed afterward. If that enforcement is not
available, qualification fails before launching ModSync. OS resolver traffic is
outside this program rule; no claim of zero system DNS traffic is made.

A Python TCP relay withholds every seeder byte until the real
`DirectPeerSession::fetch_authored_inner` scratch payload exists. The probe opens
that payload using native `CreateFileW` with FILE_SHARE_READ and FILE_SHARE_WRITE,
omitting FILE_SHARE_DELETE. It requires `DeleteFileW` to fail with error 32 before
allowing transfer bytes. A separate sentinel file cannot be used because
`only_file` requires exactly one archive in the scratch child.

The log-reader thread releases the handle only after the actual guard emits its
retry event with error 5 or 32. Acceptance requires the subsequent successful
guard-removal event, a zero fetch exit, an absent scratch child, and the exact
expected downloaded archive SHA-256. Outer session TempDir cleanup alone cannot
satisfy the guard event. No fixed delay controls lock release. Timeouts fail
qualification. Complete seed/fetch logs, event ordering, source and binary hashes,
toolchain identity and enforced firewall configuration accompany the result.

Run on a disposable, elevated native Windows host with enabled firewall profiles:

```powershell
python tools/modsync-ci/windows_scratch_cleanup.py --binary target/debug/modsync.exe --receipt-dir qualification --source-sha (git rev-parse HEAD)
```

This qualifies only the direct peer session cleanup after a real deny-delete
handle. It does not qualify Cascade transport, retry exhaustion, GUI/tray behavior,
other Windows architectures, macOS, or packaged release-profile behavior. The
separate public Release workflow and its acceptance fields are unchanged.
