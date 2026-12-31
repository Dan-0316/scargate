# Personal engineering rules (transferable across ML experiment repos)

- Treat published or baseline model artifact directories as frozen and immutable. Never overwrite or edit files inside a published reference run; launch every new candidate into a fresh output location and compare against the unchanged baseline.
- Always check the authoritative current GPU/worker assignment before launching training, and re-check after config edits or data preparation. Never chain the hardware probe and the training launch in the same shell call—inspect the probe output first. If the latest probe fails or reports a T4 or ineligible worker, leave training stopped while keeping requested config edits intact.
- If the exact same environment or dependency setup command fails three times in a row, stop blind retries. Inspect the actual error, check troubleshooting docs and local caches to separate transient locks from unreachable mirrors or corrupted artifacts before retrying.
