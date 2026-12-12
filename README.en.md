# SCNet Desktop Widget

[中文](README.md)

A native Windows/Tk widget for your SSH-accessible Slurm cluster. It runs independently of Codex and needs no remote installation or third-party runtime Python packages. Its read-only SSH support is extracted from [mcp-scnet-hpc](https://github.com/OVER4041/mcp-scnet-hpc).

Shows running/pending counts, today's completions/failures, selected-job elapsed/wait time, requested CPUs/memory (a `--mem=0` request is shown as 整节点内存, whole-node memory, instead of 0 MiB), per-job calculation stage progress, Slurm array completion, and total run time / core hours over the listed jobs. Compact/expanded layouts support dragging, pinning, manual refresh and 30/60/120/300-second intervals.

Install Python 3.11+ with Tkinter and OpenSSH. Verify the SSH alias and host key yourself. Copy `config.example.toml` to `config.local.toml` and set `ssh_host`; copy `widget.example.json` to `widget.local.json`. Double-click `启动超算挂件.vbs` or run `pythonw launch-widget.pyw`. Keep the computer awake and connected. No login autostart is installed.

Configure watched IDs and remote-relative log paths as described in the Chinese README. After package installation, use `scnet-desktop-widget --widget-config widget.local.json`; `--once` prints one live snapshot without opening a window.

Lost connections retain the last snapshot and freeze interpolated timers. Missing queue jobs remain unconfirmed until accounting responds. Steps are excluded; arrays count tasks. Today's counts use the cluster date/end time. Cancellations do not count as failures. Requested memory is not RSS. EPW progress is stage-specific, not an overall ETA. Scheduler completion does not establish scientific convergence.

The widget never submits/cancels jobs or automatically accepts unknown host keys. Closing it does not affect computations. Personal configuration, credentials and runtime state are excluded. It does not itself wake an AI conversation.

For offline tests set `PYTHONPATH=src` and run `python -m unittest discover -s tests -v`. See [CHANGELOG.md](CHANGELOG.md).

### Automatic log discovery

The widget follows active jobs without a job ID or log mapping. It reads scheduler paths and simple stdout redirects as text, and checks the job directory plus its `logs` directory for filenames containing the current job ID. This also finds EPW logs created by Python drivers. It reads at most six logs per job (a 2 KiB head plus a tail of at most 6 KiB / 160 lines), checks resolved paths against `remote_root`, and never executes the submitted script. Home directories are not scanned. `job_logs` remains an explicit override for unusual paths. Manual job selection stays selected for the current session. Log failures do not discard scheduler updates; progress refers to the current phase.

### Yield to fullscreen apps

On Windows, the widget checks the foreground app once a second and temporarily removes topmost status when its client area covers its display. Leaving fullscreen restores the existing preference; a manually disabled topmost preference stays disabled. Borderless fullscreen and secondary-monitor coordinates are supported. Ordinary maximized windows, the desktop and the widget itself are excluded. Settings dialogs follow the same policy.

Run `python scripts/verify_fullscreen.py` on an interactive Windows desktop for a short live test. It creates a separate test window, exercises fullscreen / borderless / maximized / minimized transitions, verifies the native topmost flag, and closes automatically without connecting to HPC.

### Estimated remaining phase time

Compact and expanded views show an approximate remaining q-point phase time, using `(total - current) / recent progress rate`. The rate uses at most 10 minutes and 32 observations, including idle intervals, and needs at least 30 seconds with positive progress. Samples stay in the local snapshot across short restarts. Job, log, total, counter or runtime changes reset sampling. Stalled output, insufficient data and inactive jobs suppress an estimate. This is the current phase only; it excludes subsequent stages. While offline or stale, the last estimate counts down by the time elapsed since it was made, marked 待同步 (awaiting sync); it never goes below zero and never reuses the old speed.

Slow counters (for example EPW phonon self-energy, one fine q point every few minutes) are estimated step to step: speed comes from the time between steps, the step in progress is credited, and the estimate counts down between steps instead of swinging at each step. The plateau only enters the speed once the current step exceeds 1.5x the usual step time, so real slowdowns still raise the estimate. Up to an hour of samples is kept until five steps are in view; estimates from fewer than five steps are marked as rough.

ShengBTE's iterative BTE solve has no fixed total. The widget keeps each iteration's timer and relative change for the current temperature, reads `eps` and `maxiter` from the `CONTROL` file next to the log (ShengBTE defaults 1e-5 and 1000 when absent), projects the recent per-iteration ratio of the relative change down to `eps` (capped at `maxiter`), and multiplies by the typical iteration time. There is no extrapolation when the change is not falling; fewer than five iterations are marked as rough.

### All running jobs, cache and arrays

Every refresh reads the logs of all running jobs (at most 8, over 3 parallel SSH sessions), focused job first. The job list has a progress column, and each job's last reading is cached in the local `.state/` snapshot, so a restarted widget immediately shows the last stage and a counted-down estimate. One unreadable log only affects that job.

Array tasks (`101_7`) find logs named after the task's own scheduler JobId, below the work directory (depth 4; scratch, `*.save`, inputs and binaries skipped). Script analysis resolves `${VAR:?}`, `${VAR:-default}`, Bash arrays and `${name[$task]}` so each task finds its own run directory, skips embedded here-documents, and leaves unresolved values unknown. The widget shows whole-array completion and estimates the remaining array time from the median duration of finished tasks and the number running in parallel.

### Core hours

Total run time and core hours are summed over the jobs in the widget's list (queued, running and ended today): run time × allocated CPUs, with running jobs advancing between refreshes. The former `project_ledger` option was removed; an existing key is ignored.

### EPW stages

The current EPW stage is taken from the last marker in the log. The Wannierization run is followed through Wannier overlaps, Wannier90, kgmap, coarse-grid e-ph (`q(N)` counted against `nq1`–`nq3` from the same-named input), velocity, Bloch2wane/Bloch2wanp counters, writing the Wannier representation, the fine grid and completion. Phonon self-energy (linewidth) runs count `ismear = .. iq = N` against "We only need to compute N q-points"; mid-file stage summary lines are read ahead of the tail. The program banner is searched in the first 16 KiB because EPW's ASCII banner pushes `Program EPW` past the 2 KiB head. Logs passed as literal arguments to shell helpers after `cd` (for example `run epw.x epw_wannier.in epw_wannier.out`) are discovered and read only if written since the job started. A normally finished earlier step no longer outranks the running log.

### Phonons and phonon BTE

The widget recognizes QE PH DFPT/representation/inner iterations, force SCF accuracy, Phonopy stage messages, and ShengBTE spectrum, matrix-element percentage, temperature, BTE iterations and relative changes. Explicit totals (matrix elements or completed batch items) receive an observed-speed ETA; BTE iterations are extrapolated from the convergence rate as described above. SCF convergence has no known iteration total and is not extrapolated. QE PW force runs are also recognized from `disp0006.out`-style names, and the SCF convergence threshold is shown next to the accuracy. Numerical/program completion is distinct from scheduler completion and physical convergence.

Fixed-name logs in the job directory or its `logs` directory are eligible only inside the recorded job time window; concurrent allocations sharing the directory disable this inference. Explicit `job_logs` mappings remain supported. Historical job directories can be recovered from accounting. Reads remain bounded to six small files/header-and-tail segments, with resolved path checks.

An optional atomically written `monitor-progress.json` may contain `{"job_id":"123456","program":"force_batch","phase":"ifc3","completed":12,"total":128}`. The ID must match; completed counts must describe successful work, not the currently running item. Supported programs: `force_batch`, `Phonopy`, `QE PH`, `ShengBTE`; phase identifiers use lowercase letters/digits/underscores. No batch total is inferred when the driver does not provide it. `status: failed` suppresses ETA.

Run `python scripts/verify_phonon.py` (Tk/Pillow) to replay synthetic program-log format samples without HPC access.

All numeric values in public fixtures are invented for parser tests. Real computation logs and local verification records are excluded from publication.
