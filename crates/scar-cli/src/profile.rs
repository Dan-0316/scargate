//! Opt-in numeric timings. Never write diagnostics into the hook protocol or worktree.
use std::io;
use std::path::{Path, PathBuf};
use std::time::Instant;

#[derive(Default, serde::Serialize)]
pub(super) struct Profile {
    #[serde(skip)]
    last: Option<Instant>,
    pub cli_us: u64,
    pub store_open_us: u64,
    pub normalize_us: u64,
    pub policy_load_us: u64,
    pub analyze_us: u64,
    pub plan_us: u64,
    pub history_probe_us: u64,
    pub history_decode_us: u64,
    pub history_rows: usize,
    pub history_json_bytes: usize,
    pub witness_us: u64,
    pub witness_captured: bool,
    pub evaluate_us: u64,
    pub playbook_us: u64,
    pub persist_us: u64,
}

impl Profile {
    pub fn start(start: Instant) -> Self {
        Self {
            last: (std::env::var_os("SCARGATE_PROFILE").as_deref() == Some("1".as_ref()))
                .then_some(start),
            ..Self::default()
        }
    }

    pub fn lap(&mut self) -> u64 {
        let Some(last) = self.last.as_mut() else {
            return 0;
        };
        let now = Instant::now();
        let elapsed = now.duration_since(*last);
        *last = now;
        elapsed.as_micros() as u64
    }

    pub fn save(&self, root: &Path) -> io::Result<()> {
        if self.last.is_none() {
            return Ok(());
        }
        let dir = std::env::var_os("SCARGATE_PROFILE_DIR")
            .map_or_else(std::env::temp_dir, PathBuf::from)
            .canonicalize()?;
        if dir.starts_with(root.canonicalize()?) {
            return Ok(());
        }
        let mut file = tempfile::Builder::new()
            .prefix("scargate-hook-")
            .suffix(".json")
            .tempfile_in(dir)?;
        serde_json::to_writer(&mut file, self)?;
        file.keep()?;
        Ok(())
    }
}
