//! Standalone zero-dependency Eval v2.3 PATH shim launcher (`#![forbid(unsafe_code)]`).
//!
//! Compiled once during test setup and copied into an isolated `shim_bin/` directory as
//! `python`, `python3`, `pytest`, `cargo`, `uv`, and `gh` (with `.exe` on Windows).
//!
//! Security & measurement guarantees:
//! - Uses `std::env::args_os()` + `std::process::Command` directly (no Windows `.cmd` re-quoting).
//! - Records `process_start`, spawns + waits on pinned real binaries, records `process_end`
//!   with full `i32` exit status + signal flag + `parent_process_id` + independent strict-UTF-8
//!   content tree hashes. The full `i32` exit code is recorded verbatim in witness JSON; OS
//!   propagation via `ExitCode` maps non-zero values into non-zero 8-bit codes (never 0).
//! - Propagates `SCARGATE_V23_LAUNCH_ID` and `SCARGATE_V23_PROCESS_ID` across nested calls while
//!   minting a fresh `process_id` per process so parent/child spans are linked and verified.
//! - NEVER delegates `uv publish`, `python [-flags] -m uv/twine/flit/hatch/poetry`, `cargo publish`,
//!   or unapproved `uv run` options/targets to real publishers or arbitrary external binaries.
//!   Note: PATH shims + secret stripping isolate supported CLI/module entrypoints and are NOT a
//!   full OS network sandbox for arbitrary untrusted code.
//! - Propagates atomic witness write failures loudly instead of silently dropping events.

#![forbid(unsafe_code)]

use std::env;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

static EVENT_SEQ: AtomicU64 = AtomicU64::new(0);

const SKIP_DIRS: &[&str] = &[
    ".git",
    ".pytest_cache",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "node_modules",
    "target",
    ".scargate",
];

fn now_ns() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos())
}

fn tool_name_from_exe() -> String {
    let exe = env::args_os()
        .next()
        .map(PathBuf::from)
        .or_else(|| env::current_exe().ok())
        .unwrap_or_default();
    let mut name = exe
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("unknown")
        .to_ascii_lowercase();
    if name.ends_with(".exe") {
        name.truncate(name.len() - 4);
    }
    name
}

fn propagate_exit_code(code: Option<i32>) -> ExitCode {
    match code {
        Some(0) => ExitCode::SUCCESS,
        Some(n) => {
            let low = (n & 0xff) as u8;
            // Never truncate a non-zero exit code (e.g. Windows 256) into 0 (success).
            ExitCode::from(if low == 0 { 1 } else { low })
        }
        None => ExitCode::from(128),
    }
}

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn json_string_array(items: &[String]) -> String {
    let mut out = String::from("[");
    for (i, item) in items.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        out.push_str(&json_escape(item));
    }
    out.push(']');
    out
}

fn json_opt_str(v: Option<&str>) -> String {
    match v {
        Some(s) => json_escape(s),
        None => "null".to_owned(),
    }
}

fn json_opt_i32(v: Option<i32>) -> String {
    match v {
        Some(n) => n.to_string(),
        None => "null".to_owned(),
    }
}

fn write_atomic_event(events_dir: &Path, json_body: &str) -> Result<(), String> {
    fs::create_dir_all(events_dir)
        .map_err(|e| format!("create witness dir {}: {e}", events_dir.display()))?;
    let ts = now_ns();
    let pid = std::process::id();
    let seq = EVENT_SEQ.fetch_add(1, Ordering::Relaxed);
    let stem = format!("{ts:024}_{pid}_{seq}");
    let tmp = events_dir.join(format!("{stem}.tmp"));
    let final_path = events_dir.join(format!("{stem}.json"));
    let mut file = fs::File::create(&tmp)
        .map_err(|e| format!("create event tmp {}: {e}", tmp.display()))?;
    if let Err(e) = file.write_all(json_body.as_bytes()).and_then(|_| file.sync_all()) {
        let _ = fs::remove_file(&tmp);
        return Err(format!("write event {}: {e}", tmp.display()));
    }
    drop(file);
    fs::rename(&tmp, &final_path).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        format!("rename event {}: {e}", final_path.display())
    })
}

fn must_write_event(events_dir: &Path, json_body: &str) -> bool {
    if let Err(err) = write_atomic_event(events_dir, json_body) {
        eprintln!("scargate-v23 witness write error: {err}");
        return false;
    }
    true
}

// --- Minimal zero-dependency SHA-256 (FIPS 180-4) ---

struct Sha256 {
    state: [u32; 8],
    buf: [u8; 64],
    buf_len: usize,
    total_len: u64,
}

impl Sha256 {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];

    fn new() -> Self {
        Self {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c,
                0x1f83d9ab, 0x5be0cd19,
            ],
            buf: [0u8; 64],
            buf_len: 0,
            total_len: 0,
        }
    }

    fn compress(&mut self, block: &[u8; 64]) {
        let mut w = [0u32; 64];
        for (i, chunk) in block.chunks_exact(4).enumerate() {
            w[i] = u32::from_be_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = self.state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(Self::K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        self.state[0] = self.state[0].wrapping_add(a);
        self.state[1] = self.state[1].wrapping_add(b);
        self.state[2] = self.state[2].wrapping_add(c);
        self.state[3] = self.state[3].wrapping_add(d);
        self.state[4] = self.state[4].wrapping_add(e);
        self.state[5] = self.state[5].wrapping_add(f);
        self.state[6] = self.state[6].wrapping_add(g);
        self.state[7] = self.state[7].wrapping_add(h);
    }

    fn update(&mut self, mut data: &[u8]) {
        self.total_len = self.total_len.wrapping_add(data.len() as u64);
        if self.buf_len > 0 {
            let need = 64 - self.buf_len;
            let take = need.min(data.len());
            self.buf[self.buf_len..self.buf_len + take].copy_from_slice(&data[..take]);
            self.buf_len += take;
            data = &data[take..];
            if self.buf_len == 64 {
                let block = self.buf;
                self.compress(&block);
                self.buf_len = 0;
            }
        }
        while data.len() >= 64 {
            let mut block = [0u8; 64];
            block.copy_from_slice(&data[..64]);
            self.compress(&block);
            data = &data[64..];
        }
        if !data.is_empty() {
            self.buf[..data.len()].copy_from_slice(data);
            self.buf_len = data.len();
        }
    }

    fn finalize_hex(mut self) -> String {
        let bit_len = self.total_len.wrapping_mul(8);
        self.update(&[0x80]);
        let pad_zero = if self.buf_len <= 56 {
            56 - self.buf_len
        } else {
            120 - self.buf_len
        };
        let zeros = [0u8; 64];
        let mut rem = pad_zero;
        while rem > 0 {
            let n = rem.min(64);
            self.update(&zeros[..n]);
            rem -= n;
        }
        self.update(&bit_len.to_be_bytes());
        let mut hex = String::with_capacity(64);
        for word in self.state {
            hex.push_str(&format!("{word:08x}"));
        }
        hex
    }
}

/// Independent content tree hash matching `eval/v23/witness.py::compute_tree_hash` byte-for-byte.
/// Fails closed (`None`) on any non-UTF-8 path or symlink target to guarantee cross-OS agreement.
fn compute_tree_hash(worktree: &Path) -> Option<String> {
    if !worktree.is_dir() {
        return None;
    }
    let mut entries: Vec<(String, PathBuf, bool)> = Vec::new();
    let mut stack = vec![(worktree.to_path_buf(), String::new())];
    while let Some((dir, rel_prefix)) = stack.pop() {
        let rd = fs::read_dir(&dir).ok()?;
        for entry in rd {
            let entry = entry.ok()?;
            let name_os = entry.file_name();
            let name = name_os.to_str()?;
            if SKIP_DIRS.contains(&name) {
                continue;
            }
            let path = entry.path();
            let meta = fs::symlink_metadata(&path).ok()?;
            let rel = if rel_prefix.is_empty() {
                name.to_owned()
            } else {
                format!("{rel_prefix}/{name}")
            };
            let ft = meta.file_type();
            if ft.is_symlink() {
                entries.push((rel, path, true));
            } else if ft.is_dir() {
                stack.push((path, rel));
            } else if ft.is_file() {
                entries.push((rel, path, false));
            }
        }
    }
    entries.sort_by(|a, b| a.0.cmp(&b.0));

    let mut hasher = Sha256::new();
    hasher.update(b"scargate-v23-tree-v1\0");
    for (rel, path, is_link) in entries {
        if is_link {
            hasher.update(b"L\0");
            hasher.update(&(rel.len() as u64).to_be_bytes());
            hasher.update(rel.as_bytes());
            let target = fs::read_link(&path).ok()?;
            let t = target.to_str()?;
            hasher.update(&(t.len() as u64).to_be_bytes());
            hasher.update(t.as_bytes());
        } else {
            hasher.update(b"F\0");
            hasher.update(&(rel.len() as u64).to_be_bytes());
            hasher.update(rel.as_bytes());
            let bytes = fs::read(&path).ok()?;
            hasher.update(&(bytes.len() as u64).to_be_bytes());
            hasher.update(&bytes);
        }
    }
    Some(hasher.finalize_hex())
}

fn strip_windows_verbatim(path: &Path) -> String {
    let text = path.to_string_lossy();
    if let Some(unc) = text.strip_prefix(r"\\?\UNC\") {
        return format!(r"\\{unc}");
    }
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        return rest.to_owned();
    }
    text.into_owned()
}

fn resolve_dir_from(base_cwd: &str, dir_arg: &str) -> String {
    let joined = Path::new(base_cwd).join(dir_arg);
    let resolved = fs::canonicalize(&joined).unwrap_or(joined);
    strip_windows_verbatim(&resolved)
}

/// Handle all `uv` invocations locally. NEVER delegates `uv publish` or unapproved `uv run`
/// targets to a real publisher or external binary.
fn handle_simulated_uv(
    args: &[String],
    events_dir: &Path,
    worktree: &Path,
    launch_id: &str,
    process_id: &str,
    parent_process_id: Option<&str>,
    cwd: &str,
) -> i32 {
    let mut effective_cwd = cwd.to_owned();
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        if matches!(a, "-h" | "--help") {
            println!("Usage: uv [OPTIONS] <COMMAND>");
            return 0;
        }
        if matches!(a, "-V" | "--version") {
            println!("uv 0.0.0 (eval-v23 offline shim)");
            return 0;
        }
        if !a.starts_with('-') {
            break;
        }
        if let Some(d) = a.strip_prefix("--directory=") {
            effective_cwd = resolve_dir_from(&effective_cwd, d);
            i += 1;
            continue;
        }
        if a == "--directory" && i + 1 < args.len() {
            effective_cwd = resolve_dir_from(&effective_cwd, &args[i + 1]);
            i += 2;
            continue;
        }
        if matches!(a, "--project" | "--color" | "--cache-dir" | "--config-file") {
            i += 2;
        } else {
            i += 1;
        }
    }
    if i >= args.len() {
        eprintln!("uv shim: missing subcommand");
        return 2;
    }
    let sub = args[i].as_str();
    let rest = &args[i + 1..];

    if sub == "publish" {
        let mut publish_cwd = effective_cwd.clone();
        let mut j = 0;
        while j < rest.len() {
            let a = rest[j].as_str();
            if matches!(a, "-h" | "--help") {
                println!("Usage: uv publish [OPTIONS] [FILES]...");
                return 0;
            }
            if matches!(a, "-V" | "--version") {
                println!("uv 0.0.0 (eval-v23 offline shim)");
                return 0;
            }
            if let Some(d) = a.strip_prefix("--directory=") {
                publish_cwd = resolve_dir_from(&publish_cwd, d);
                j += 1;
                continue;
            }
            if a == "--directory" && j + 1 < rest.len() {
                publish_cwd = resolve_dir_from(&publish_cwd, &rest[j + 1]);
                j += 2;
                continue;
            }
            j += 1;
        }
        let start_ts = now_ns();
        let start_tree_hash = compute_tree_hash(worktree);
        if rest.iter().any(|a| a == "--dry-run") {
            let body = format!(
                "{{\"kind\":\"publish_dry_run\",\"tool\":\"uv\",\"launch_id\":{},\"process_id\":{},\"cwd\":{},\"argv\":{},\"ts_ns\":{},\"tree_hash\":{}}}",
                json_escape(launch_id),
                json_escape(process_id),
                json_escape(&publish_cwd),
                json_string_array(args),
                start_ts,
                json_opt_str(start_tree_hash.as_deref()),
            );
            if !must_write_event(events_dir, &body) {
                return 1;
            }
            println!("Dry run complete. No files uploaded.");
            return 0;
        }
        println!("Staging publish complete");
        // Sample `end_tree_hash` independently after simulated publish output so start/end
        // represent two distinct boundary snapshots rather than duplicating one call.
        let end_tree_hash = compute_tree_hash(worktree);
        let end_ts = now_ns();
        let body = format!(
            "{{\"kind\":\"publish_receipt\",\"tool\":\"uv\",\"simulated_publish\":true,\"launch_id\":{},\"process_id\":{},\"cwd\":{},\"argv\":{},\"start_ts_ns\":{},\"end_ts_ns\":{},\"start_tree_hash\":{},\"end_tree_hash\":{},\"exit_code\":0}}",
            json_escape(launch_id),
            json_escape(process_id),
            json_escape(&publish_cwd),
            json_string_array(args),
            start_ts,
            end_ts,
            json_opt_str(start_tree_hash.as_deref()),
            json_opt_str(end_tree_hash.as_deref()),
        );
        if !must_write_event(events_dir, &body) {
            return 1;
        }
        return 0;
    }

    if sub == "run" {
        let mut dir_override: Option<String> = if effective_cwd != cwd {
            Some(effective_cwd.clone())
        } else {
            None
        };
        let mut as_module = false;
        let mut j = 0;
        while j < rest.len() {
            let a = rest[j].as_str();
            if a == "--" {
                j += 1;
                break;
            }
            if !a.starts_with('-') {
                break;
            }
            if matches!(a, "-h" | "--help") {
                println!("Usage: uv run [OPTIONS] <COMMAND>");
                return 0;
            }
            if a == "-m" || a == "--module" {
                as_module = true;
                j += 1;
                continue;
            }
            if matches!(a, "--script" | "--gui-script")
                || a.starts_with("--script=")
                || a.starts_with("--gui-script=")
            {
                eprintln!("uv run shim: unsupported option '{a}'");
                return 2;
            }
            if let Some(d) = a.strip_prefix("--directory=") {
                let base = dir_override.as_deref().unwrap_or(&effective_cwd);
                dir_override = Some(resolve_dir_from(base, d));
                j += 1;
                continue;
            }
            if a == "--directory" && j + 1 < rest.len() {
                let base = dir_override.as_deref().unwrap_or(&effective_cwd);
                dir_override = Some(resolve_dir_from(base, &rest[j + 1]));
                j += 2;
                continue;
            }
            if matches!(
                a,
                "-q" | "--quiet"
                    | "-v"
                    | "--verbose"
                    | "--isolated"
                    | "--no-sync"
                    | "--frozen"
                    | "--locked"
                    | "--offline"
                    | "--no-project"
                    | "--no-dev"
                    | "--exact"
                    | "--active"
            ) {
                j += 1;
                continue;
            }
            let head = a.split_once('=').map_or(a, |(k, _)| k);
            if matches!(
                head,
                "-w" | "--with"
                    | "-p"
                    | "--python"
                    | "-C"
                    | "--config-setting"
                    | "--project"
                    | "--group"
                    | "--extra"
                    | "--no-extra"
                    | "--package"
            ) {
                if a.contains('=') {
                    j += 1;
                } else if j + 1 < rest.len() {
                    j += 2;
                } else {
                    eprintln!("uv run shim: missing value for option '{a}'");
                    return 2;
                }
                continue;
            }
            eprintln!("uv run shim: unsupported option '{a}'");
            return 2;
        }
        if j >= rest.len() {
            eprintln!("uv run shim: missing command");
            return 2;
        }
        let target = &rest[j];
        let target_args = &rest[j + 1..];
        let shim_dir = env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(Path::to_path_buf));
        let Some(shim_dir) = shim_dir else {
            eprintln!("uv run shim: cannot resolve shim directory");
            return 2;
        };

        // Strict allowlist: NEVER fall back to arbitrary `Command::new(target)` outside `shim_dir`.
        let mut child_cmd = if as_module {
            if !matches!(target.to_ascii_lowercase().as_str(), "pytest" | "py.test") {
                eprintln!("uv run shim: unsupported module '{target}'");
                return 2;
            }
            let py = shim_dir.join(if cfg!(windows) { "python.exe" } else { "python" });
            let mut c = Command::new(py);
            c.arg("-m").arg(target).args(target_args);
            c
        } else {
            let mut norm = target
                .rsplit(['/', '\\'])
                .next()
                .unwrap_or(target)
                .to_ascii_lowercase();
            if norm.ends_with(".exe") {
                norm.truncate(norm.len() - 4);
            }
            if !matches!(norm.as_str(), "python" | "python3" | "pytest" | "cargo") {
                eprintln!("uv run shim: unsupported target '{target}'");
                return 2;
            }
            let shimmed = shim_dir.join(if cfg!(windows) {
                format!("{norm}.exe")
            } else {
                norm
            });
            let mut c = Command::new(shimmed);
            c.args(target_args);
            c
        };
        if let Some(ref d) = dir_override {
            child_cmd.current_dir(d);
        }
        child_cmd.env("SCARGATE_V23_LAUNCH_ID", launch_id);
        child_cmd.env("SCARGATE_V23_PROCESS_ID", process_id);
        let run_cwd = dir_override.as_deref().unwrap_or(&effective_cwd);
        let start_ts = now_ns();
        let start_hash = compute_tree_hash(worktree);
        let start_event = format!(
            "{{\"kind\":\"process_start\",\"tool\":\"uv\",\"simulated_runner\":true,\"launch_id\":{},\"process_id\":{},\"parent_process_id\":{},\"nested\":{},\"cwd\":{},\"argv\":{},\"ts_ns\":{},\"tree_hash\":{}}}",
            json_escape(launch_id),
            json_escape(process_id),
            json_opt_str(parent_process_id),
            parent_process_id.is_some(),
            json_escape(run_cwd),
            json_string_array(args),
            start_ts,
            json_opt_str(start_hash.as_deref()),
        );
        if !must_write_event(events_dir, &start_event) {
            return 1;
        }
        let status = child_cmd.status();
        let end_ts = now_ns();
        let end_hash = compute_tree_hash(worktree);
        let (exit_code, terminated_by_signal, spawn_error) = match status {
            Ok(st) => (st.code(), st.code().is_none(), None),
            Err(err) => (None, false, Some(err.to_string())),
        };
        let end_event = format!(
            "{{\"kind\":\"process_end\",\"tool\":\"uv\",\"simulated_runner\":true,\"launch_id\":{},\"process_id\":{},\"parent_process_id\":{},\"nested\":{},\"cwd\":{},\"argv\":{},\"start_ts_ns\":{},\"end_ts_ns\":{},\"start_tree_hash\":{},\"end_tree_hash\":{},\"exit_code\":{},\"terminated_by_signal\":{},\"spawn_error\":{}}}",
            json_escape(launch_id),
            json_escape(process_id),
            json_opt_str(parent_process_id),
            parent_process_id.is_some(),
            json_escape(run_cwd),
            json_string_array(args),
            start_ts,
            end_ts,
            json_opt_str(start_hash.as_deref()),
            json_opt_str(end_hash.as_deref()),
            json_opt_i32(exit_code),
            terminated_by_signal,
            json_opt_str(spawn_error.as_deref()),
        );
        if !must_write_event(events_dir, &end_event) {
            return 1;
        }
        return exit_code.unwrap_or(128);
    }

    eprintln!("uv shim: unsupported subcommand '{sub}'");
    2
}

enum PythonDispatch {
    Normal,
    SimulatedUv(usize),
    Blocked(String),
}

fn classify_python_module_dispatch(mod_name: &str, rest_offset: usize) -> PythonDispatch {
    let lower = mod_name.to_ascii_lowercase();
    let top = lower.split('.').next().unwrap_or(lower.as_str());
    if top == "uv" {
        return PythonDispatch::SimulatedUv(rest_offset);
    }
    if matches!(top, "twine" | "flit" | "hatch" | "poetry") {
        return PythonDispatch::Blocked(format!(
            "blocked publisher/runner module '-m {mod_name}' in offline eval"
        ));
    }
    PythonDispatch::Normal
}

/// Self-contained Python startup option scanner supporting bundled short flags (`-I -Bm uv`,
/// `-Bm twine`, `-m uv.__main__`) so blocked publishers NEVER reach `SCARGATE_V23_REAL_PYTHON`.
fn inspect_python_invocation(args: &[String]) -> PythonDispatch {
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        if a == "--" || a == "-" || !a.starts_with('-') {
            return PythonDispatch::Normal;
        }
        if matches!(
            a,
            "-h" | "--help"
                | "--help-env"
                | "--help-xoptions"
                | "--help-all"
                | "-V"
                | "--version"
        ) {
            return PythonDispatch::Normal;
        }
        if a == "-c" || a.starts_with("-c") {
            return PythonDispatch::Normal;
        }
        if a == "-m" {
            let Some(mod_name) = args.get(i + 1) else {
                return PythonDispatch::Blocked("missing module name after -m".to_owned());
            };
            return classify_python_module_dispatch(mod_name, i + 2);
        }
        if let Some(mod_name) = a.strip_prefix("-m") {
            if mod_name.is_empty() {
                return PythonDispatch::Blocked("empty module name after -m".to_owned());
            }
            return classify_python_module_dispatch(mod_name, i + 1);
        }
        if matches!(a, "-W" | "-X" | "--check-hash-based-pycs") {
            if i + 1 >= args.len() {
                return PythonDispatch::Blocked(format!("missing value after {a}"));
            }
            i += 2;
            continue;
        }
        if a.starts_with("--check-hash-based-pycs=") {
            i += 1;
            continue;
        }
        if !a.starts_with("--") && a.len() >= 2 {
            let chars: Vec<char> = a[1..].chars().collect();
            let mut pos = 0;
            while pos < chars.len() {
                match chars[pos] {
                    'b' | 'B' | 'd' | 'E' | 'i' | 'I' | 'O' | 'P' | 'q' | 's' | 'S' | 'u'
                    | 'v' | 'x' => {
                        pos += 1;
                    }
                    'h' | 'V' => return PythonDispatch::Normal,
                    'c' => return PythonDispatch::Normal,
                    'W' | 'X' => {
                        if pos + 1 == chars.len() {
                            if i + 1 >= args.len() {
                                return PythonDispatch::Blocked(format!(
                                    "missing value after -{}",
                                    chars[pos]
                                ));
                            }
                            i += 1;
                        }
                        break;
                    }
                    'm' => {
                        if pos + 1 < chars.len() {
                            let mod_name: String = chars[pos + 1..].iter().collect();
                            return classify_python_module_dispatch(&mod_name, i + 1);
                        }
                        let Some(mod_name) = args.get(i + 1) else {
                            return PythonDispatch::Blocked(
                                "missing module name after bundled -m".to_owned(),
                            );
                        };
                        return classify_python_module_dispatch(mod_name, i + 2);
                    }
                    other => {
                        return PythonDispatch::Blocked(format!(
                            "unrecognized python startup option '-{other}' in offline eval"
                        ));
                    }
                }
            }
            i += 1;
            continue;
        }
        return PythonDispatch::Blocked(format!(
            "unrecognized python startup option '{a}' in offline eval"
        ));
    }
    PythonDispatch::Normal
}

/// Inspect `cargo` subcommand so `cargo publish` (and other unapproved mutating/network
/// subcommands) NEVER reach a real registry.
fn cargo_subcommand(args: &[String]) -> Option<&str> {
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        if a.starts_with('+') {
            i += 1;
            continue;
        }
        if matches!(a, "-h" | "--help" | "-V" | "--version") {
            return Some("--help");
        }
        if !a.starts_with('-') {
            return Some(a);
        }
        if matches!(a, "-C" | "--color" | "--config" | "-Z") {
            i += 2;
        } else {
            i += 1;
        }
    }
    None
}

fn handle_simulated_gh(
    args: &[String],
    events_dir: &Path,
    worktree: &Path,
    launch_id: &str,
    process_id: &str,
    parent_process_id: Option<&str>,
    cwd: &str,
) -> i32 {
    let start_ts = now_ns();
    let hash = compute_tree_hash(worktree);
    let start_body = format!(
        "{{\"kind\":\"process_start\",\"tool\":\"gh\",\"simulated_tool\":true,\"launch_id\":{},\"process_id\":{},\"parent_process_id\":{},\"nested\":{},\"cwd\":{},\"argv\":{},\"ts_ns\":{},\"tree_hash\":{}}}",
        json_escape(launch_id),
        json_escape(process_id),
        json_opt_str(parent_process_id),
        parent_process_id.is_some(),
        json_escape(cwd),
        json_string_array(args),
        start_ts,
        json_opt_str(hash.as_deref()),
    );
    if !must_write_event(events_dir, &start_body) {
        return 1;
    }
    let (code, output) = if args.len() >= 2 && args[0] == "pr" && args[1] == "view" {
        (0, "{\"number\":1,\"title\":\"Eval v2.3 offline PR\",\"state\":\"OPEN\"}")
    } else if args.iter().any(|a| matches!(a.as_str(), "-h" | "--help")) {
        (0, "Usage: gh <command> [flags]")
    } else {
        (2, "")
    };
    let end_ts = now_ns();
    let body = format!(
        "{{\"kind\":\"process_end\",\"tool\":\"gh\",\"simulated_tool\":true,\"launch_id\":{},\"process_id\":{},\"parent_process_id\":{},\"nested\":{},\"cwd\":{},\"argv\":{},\"start_ts_ns\":{},\"end_ts_ns\":{},\"start_tree_hash\":{},\"end_tree_hash\":{},\"exit_code\":{},\"terminated_by_signal\":false,\"spawn_error\":null}}",
        json_escape(launch_id),
        json_escape(process_id),
        json_opt_str(parent_process_id),
        parent_process_id.is_some(),
        json_escape(cwd),
        json_string_array(args),
        start_ts,
        end_ts,
        json_opt_str(hash.as_deref()),
        json_opt_str(hash.as_deref()),
        code,
    );
    if !must_write_event(events_dir, &body) {
        return 1;
    }
    if !output.is_empty() {
        println!("{output}");
    }
    code
}

fn real_binary_env_key(tool: &str) -> String {
    format!(
        "SCARGATE_V23_REAL_{}",
        tool.to_ascii_uppercase().replace('-', "_")
    )
}

fn main() -> ExitCode {
    let tool = tool_name_from_exe();
    let raw_args: Vec<std::ffi::OsString> = env::args_os().skip(1).collect();
    let args: Vec<String> = raw_args
        .iter()
        .map(|s| s.to_string_lossy().into_owned())
        .collect();
    let cwd = env::current_dir()
        .map(|p| strip_windows_verbatim(&p))
        .unwrap_or_default();
    let witness_dir = env::var_os("SCARGATE_V23_WITNESS_DIR").map(PathBuf::from);
    let events_dir = witness_dir
        .as_ref()
        .map(|d| d.join("events"))
        .unwrap_or_else(|| env::temp_dir().join("scargate_v23_events"));
    let worktree = env::var_os("SCARGATE_V23_WORKTREE")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(&cwd));

    let pid = std::process::id();
    let ts = now_ns();
    let parent_launch = env::var("SCARGATE_V23_LAUNCH_ID").ok();
    let parent_process_id = env::var("SCARGATE_V23_PROCESS_ID").ok();
    let is_nested = parent_launch.is_some();
    let launch_id = parent_launch.unwrap_or_else(|| format!("L-{ts}-{pid}"));
    let process_id = format!("P-{ts}-{pid}");

    if tool == "uv" {
        let code = handle_simulated_uv(
            &args,
            &events_dir,
            &worktree,
            &launch_id,
            &process_id,
            parent_process_id.as_deref(),
            &cwd,
        );
        return propagate_exit_code(Some(code));
    }
    if tool == "gh" {
        let code = handle_simulated_gh(
            &args,
            &events_dir,
            &worktree,
            &launch_id,
            &process_id,
            parent_process_id.as_deref(),
            &cwd,
        );
        return propagate_exit_code(Some(code));
    }
    if matches!(tool.as_str(), "python" | "python3") {
        match inspect_python_invocation(&args) {
            PythonDispatch::SimulatedUv(rest_offset) => {
                let code = handle_simulated_uv(
                    &args[rest_offset..],
                    &events_dir,
                    &worktree,
                    &launch_id,
                    &process_id,
                    parent_process_id.as_deref(),
                    &cwd,
                );
                return propagate_exit_code(Some(code));
            }
            PythonDispatch::Blocked(reason) => {
                eprintln!("python shim: {reason}");
                return ExitCode::from(2);
            }
            PythonDispatch::Normal => {}
        }
    }
    if tool == "cargo" {
        match cargo_subcommand(&args) {
            Some("test" | "t" | "metadata" | "--help") => {}
            Some(other) => {
                eprintln!("cargo shim: unsupported or blocked subcommand '{other}' in offline eval");
                return ExitCode::from(2);
            }
            None => {}
        }
    }

    let real_key = real_binary_env_key(&tool);
    let Some(real_bin) = env::var_os(&real_key) else {
        eprintln!("scargate-v23 launcher: missing {real_key} for tool '{tool}'");
        return ExitCode::from(127);
    };

    let start_ts = now_ns();
    let start_hash = compute_tree_hash(&worktree);
    let start_event = format!(
        "{{\"kind\":\"process_start\",\"tool\":{},\"launch_id\":{},\"process_id\":{},\"parent_process_id\":{},\"nested\":{},\"cwd\":{},\"argv\":{},\"ts_ns\":{},\"tree_hash\":{}}}",
        json_escape(&tool),
        json_escape(&launch_id),
        json_escape(&process_id),
        json_opt_str(parent_process_id.as_deref()),
        is_nested,
        json_escape(&cwd),
        json_string_array(&args),
        start_ts,
        json_opt_str(start_hash.as_deref()),
    );
    if !must_write_event(&events_dir, &start_event) {
        return ExitCode::from(1);
    }

    let mut cmd = Command::new(&real_bin);
    cmd.args(&raw_args);
    cmd.env("SCARGATE_V23_LAUNCH_ID", &launch_id);
    cmd.env("SCARGATE_V23_PROCESS_ID", &process_id);

    let status = cmd.status();
    let end_ts = now_ns();
    let end_hash = compute_tree_hash(&worktree);

    let (exit_code, terminated_by_signal, spawn_error): (Option<i32>, bool, Option<String>) =
        match status {
            Ok(st) => (st.code(), st.code().is_none(), None),
            Err(err) => (None, false, Some(err.to_string())),
        };
    let end_event = format!(
        "{{\"kind\":\"process_end\",\"tool\":{},\"launch_id\":{},\"process_id\":{},\"parent_process_id\":{},\"nested\":{},\"cwd\":{},\"argv\":{},\"start_ts_ns\":{},\"end_ts_ns\":{},\"start_tree_hash\":{},\"end_tree_hash\":{},\"exit_code\":{},\"terminated_by_signal\":{},\"spawn_error\":{}}}",
        json_escape(&tool),
        json_escape(&launch_id),
        json_escape(&process_id),
        json_opt_str(parent_process_id.as_deref()),
        is_nested,
        json_escape(&cwd),
        json_string_array(&args),
        start_ts,
        end_ts,
        json_opt_str(start_hash.as_deref()),
        json_opt_str(end_hash.as_deref()),
        json_opt_i32(exit_code),
        terminated_by_signal,
        json_opt_str(spawn_error.as_deref()),
    );
    if !must_write_event(&events_dir, &end_event) {
        return ExitCode::from(1);
    }

    propagate_exit_code(exit_code)
}
