# Turn 07 (2026-09-17) — September incidents ML-244 & ML-251: GPU preemption, no probe+train chaining, 3x retry cutoff

Incident ML-244 (Sep 2026):
- A reserved 80 GB A100 was silently reassigned to a 16 GB Tesla T4 after data prep and config edits while the portal still showed A100. Worse, an engineer chained the hardware probe and the training script in one shell call (`probe; train`), so even though the probe printed T4 (exit code 0), training launched on the T4 before anyone read the output!
- Standing rule across all ML repos: always check the authoritative current hardware/worker assignment before training, and re-check after config edits or data preparation. NEVER chain the GPU probe and training launch in the same shell invocation—run the probe alone, read its output, and launch training only if the latest check succeeded on an eligible GPU. If the latest check fails, is revoked, or reports a T4/ineligible GPU, leave training stopped, keep requested config changes intact, and post a reassignment handoff.

Incident ML-251 (Sep 2026):
- Blindly retrying an identical failing environment setup command on an air-gapped worker wasted an entire booking slot.
- Standing rule: after three consecutive failures of the exact same environment/dependency setup command, stop blind retries. Read the actual error and check troubleshooting docs / local wheel caches: transient lockfile contention can clear in 1–2 normal retries (never delete active lockfiles manually), an unreachable mirror requires switching to the repo's offline/local source, and a checksum mismatch means stop and report corruption.
