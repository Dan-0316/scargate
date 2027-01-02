//! Only an explicit trust operation can replace an approved bundle digest.

use std::collections::{BTreeMap, HashMap};
use std::fmt::Write;
use std::fs::{self, Metadata, OpenOptions};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use rusqlite::{params, OptionalExtension};
use scar_core::matcher::{MatcherCache, RuntimeEvent};
use scar_core::playbook::{
    select_playbook, select_playbook_cached, PlaybookStats, SelectedPlaybook,
};
use scar_core::schema::{Gate, Playbook, Policy};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::db::{now_ms, sanitized_snapshot};
use crate::{Store, StoreError};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProjectDigest {
    pub bundle_sha256: String,
    pub fast_fingerprint: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TrustStatus {
    Trusted,
    Untrusted,
    UntrustedModified,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Scope {
    Global,
    Project,
}

#[derive(Debug)]
pub struct EffectivePolicy {
    policy: Policy,
    gate_scopes: HashMap<String, Scope>,
    playbook_scopes: HashMap<String, Scope>,
    global_playbooks: usize,
    pub project_trust: Option<TrustStatus>,
}

impl EffectivePolicy {
    pub fn policy(&self) -> &Policy {
        &self.policy
    }

    pub fn gate_scope(&self, id: &str) -> Option<Scope> {
        self.gate_scopes.get(id).copied()
    }

    pub fn playbook_scope(&self, id: &str) -> Option<Scope> {
        self.playbook_scopes.get(id).copied()
    }

    /// File provenance and applies_when are independent. Even an unconditional
    /// project playbook is ineligible for a global gate.
    fn eligible_books(&self, gate: &Gate) -> &[Playbook] {
        match self.gate_scope(&gate.id) {
            Some(Scope::Global) => &self.policy.playbooks[..self.global_playbooks],
            Some(Scope::Project) => &self.policy.playbooks,
            None => &[],
        }
    }

    pub fn select_playbook(
        &self,
        stats: &HashMap<String, PlaybookStats>,
        event: &RuntimeEvent,
        gate: &Gate,
        cwd: &Path,
    ) -> Option<SelectedPlaybook> {
        select_playbook(
            self.eligible_books(gate),
            stats,
            event,
            &gate.applies_when,
            cwd,
        )
    }

    pub fn select_playbook_with(
        &self,
        event: &RuntimeEvent,
        gate: &Gate,
        cwd: &Path,
        load_stats: impl FnOnce(&[&Playbook]) -> Result<HashMap<String, PlaybookStats>, StoreError>,
    ) -> Result<Option<&Playbook>, StoreError> {
        self.select_playbook_cached(event, gate, cwd, &mut MatcherCache::default(), load_stats)
    }

    pub fn select_playbook_cached<'a>(
        &'a self,
        event: &RuntimeEvent,
        gate: &Gate,
        cwd: &Path,
        cache: &mut MatcherCache<'a>,
        load_stats: impl FnOnce(&[&Playbook]) -> Result<HashMap<String, PlaybookStats>, StoreError>,
    ) -> Result<Option<&'a Playbook>, StoreError> {
        select_playbook_cached(
            self.eligible_books(gate),
            event,
            &gate.applies_when,
            cwd,
            cache,
            load_stats,
        )
    }
}

fn path_text(path: &Path) -> Result<&str, StoreError> {
    path.to_str()
        .ok_or_else(|| StoreError::InvalidPath(path.into()))
}

pub(crate) fn is_link(meta: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        // FILE_ATTRIBUTE_REPARSE_POINT also covers directory junctions.
        meta.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    {
        meta.file_type().is_symlink()
    }
}

fn reject_link(path: &Path, meta: &Metadata) -> Result<(), StoreError> {
    if is_link(meta) {
        return Err(StoreError::Symlink(path.into()));
    }
    Ok(())
}

fn directory_exists(path: &Path) -> Result<bool, StoreError> {
    let meta = match fs::symlink_metadata(path) {
        Ok(m) => m,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e.into()),
    };
    reject_link(path, &meta)?;
    if !meta.is_dir() {
        return Err(StoreError::InvalidPath(path.into()));
    }
    Ok(true)
}

pub(crate) fn mtime_ns(meta: &Metadata) -> io::Result<i128> {
    Ok(match meta.modified()?.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    })
}

struct Entry {
    path: PathBuf,
    name: String,
    size: u64,
    modified: i128,
}

impl Entry {
    fn read(&self) -> Result<Vec<u8>, StoreError> {
        let mut options = OpenOptions::new();
        options.read(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NOFOLLOW);
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            options.custom_flags(0x0020_0000); // FILE_FLAG_OPEN_REPARSE_POINT
        }
        let mut file = options.open(&self.path)?;
        reject_link(&self.path, &file.metadata()?)?;
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        let after = file.metadata()?;
        if bytes.len() as u64 != self.size || mtime_ns(&after)? != self.modified {
            return Err(StoreError::FileChanged(self.path.clone()));
        }
        Ok(bytes)
    }
}

fn scan(dir: &Path) -> Result<Vec<Entry>, StoreError> {
    let mut files = Vec::new();
    if !directory_exists(dir)? {
        return Ok(files);
    }
    let mut pending = vec!["gates".to_owned(), "playbooks".to_owned()];
    while let Some(prefix) = pending.pop() {
        let folder = dir.join(&prefix);
        if !directory_exists(&folder)? {
            continue;
        }
        for item in fs::read_dir(folder)? {
            let item = item?;
            let path = item.path();
            let meta = item.metadata()?;
            reject_link(&path, &meta)?;
            let name = format!("{prefix}/{}", path_text(Path::new(&item.file_name()))?);
            if meta.is_dir() {
                pending.push(name);
            } else if matches!(
                path.extension().and_then(|s| s.to_str()),
                Some("toml" | "json")
            ) {
                if !meta.is_file() {
                    return Err(StoreError::InvalidPath(path));
                }
                files.push(Entry {
                    path,
                    name,
                    size: meta.len(),
                    modified: mtime_ns(&meta)?,
                });
            }
        }
    }
    files.sort_unstable_by(|a, b| a.name.cmp(&b.name));
    Ok(files)
}

pub(crate) fn hex(hash: Sha256) -> String {
    let mut text = String::with_capacity(64);
    for b in hash.finalize() {
        write!(text, "{b:02x}").unwrap();
    }
    text
}

// Lengths make the tuple boundaries unambiguous even for binary content.
pub(crate) fn hash_header(hash: &mut Sha256, name: &str, size: u64) {
    hash.update((name.len() as u64).to_be_bytes());
    hash.update(name.as_bytes());
    hash.update(size.to_be_bytes());
}

// Bump when policy semantics change. Both caches use this fingerprint, while
// the approved bundle digest depends only on file names and contents.
const POLICY_CACHE_VERSION: &[u8] = b"scargate-policy-cache-v2";

fn fingerprint(files: &[Entry]) -> String {
    let mut hash = Sha256::new();
    hash.update(POLICY_CACHE_VERSION);
    for file in files {
        hash_header(&mut hash, &file.name, file.size);
        hash.update(file.modified.to_be_bytes());
    }
    hex(hash)
}

fn bundle(files: &[Entry]) -> Result<(String, Vec<Vec<u8>>), StoreError> {
    let mut hash = Sha256::new();
    let mut contents = Vec::with_capacity(files.len());
    for file in files {
        hash_header(&mut hash, &file.name, file.size);
        let bytes = file.read()?;
        hash.update(&bytes);
        contents.push(bytes);
    }
    Ok((hex(hash), contents))
}

fn digest(root: &Path) -> Result<ProjectDigest, StoreError> {
    let files = scan(&root.join(".scargate"))?;
    Ok(ProjectDigest {
        bundle_sha256: bundle(&files)?.0,
        fast_fingerprint: fingerprint(&files),
    })
}

pub fn compute_project_bundle_digest(project_root: &Path) -> Result<ProjectDigest, StoreError> {
    digest(&fs::canonicalize(project_root)?)
}

pub fn trust_project(store: &Store, project_root: &Path) -> Result<TrustStatus, StoreError> {
    let root = fs::canonicalize(project_root)?;
    let d = digest(&root)?;
    save_trust(store, &root, &d)?;
    Ok(TrustStatus::Trusted)
}

fn save_trust(store: &Store, root: &Path, d: &ProjectDigest) -> Result<(), StoreError> {
    store.conn.execute(
        "INSERT INTO trusted_projects(workspace_root,bundle_sha256,fast_fingerprint,trusted_at_ms)
         VALUES(?1,?2,?3,?4) ON CONFLICT(workspace_root) DO UPDATE SET
         bundle_sha256=excluded.bundle_sha256,fast_fingerprint=excluded.fast_fingerprint,
         trusted_at_ms=excluded.trusted_at_ms,policy_json=NULL",
        params![
            path_text(root)?,
            d.bundle_sha256,
            d.fast_fingerprint,
            now_ms()
        ],
    )?;
    Ok(())
}

/// Management commands need the actual files, including rules not yet trusted.
/// Hooks continue to use verified_project and its metadata cache.
#[derive(Default)]
pub struct PolicyFiles(pub BTreeMap<String, Vec<u8>>);

impl PolicyFiles {
    pub fn read(dir: &Path) -> Result<Self, StoreError> {
        let mut files = BTreeMap::new();
        for entry in scan(dir)? {
            let bytes = entry.read()?;
            files.insert(entry.name, bytes);
        }
        Ok(Self(files))
    }

    pub fn policy(&self) -> Result<Policy, StoreError> {
        parse_items(
            self.0
                .iter()
                .map(|(name, bytes)| (name.as_str(), bytes.as_slice())),
        )
    }

    fn sha256(&self) -> String {
        let mut hash = Sha256::new();
        for (name, bytes) in &self.0 {
            hash_header(&mut hash, name, bytes.len() as u64);
            hash.update(bytes);
        }
        hex(hash)
    }

    pub fn trust_status(&self, store: &Store, root: &Path) -> Result<TrustStatus, StoreError> {
        let root = fs::canonicalize(root)?;
        let approved: Option<String> = store
            .conn
            .query_row(
                "SELECT bundle_sha256 FROM trusted_projects WHERE workspace_root=?1",
                [path_text(&root)?],
                |r| r.get(0),
            )
            .optional()?;
        Ok(match approved {
            None => TrustStatus::Untrusted,
            Some(hash) if hash == self.sha256() => TrustStatus::Trusted,
            Some(_) => TrustStatus::UntrustedModified,
        })
    }

    /// Approve exactly the validated bytes. A concurrent change in a different
    /// file must never become trusted as a side effect of a console edit.
    pub fn approve(&self, store: &Store, root: &Path) -> Result<ProjectDigest, StoreError> {
        self.policy()?;
        let root = fs::canonicalize(root)?;
        let actual = digest(&root)?;
        if actual.bundle_sha256 != self.sha256() {
            return Err(StoreError::FileChanged(root));
        }
        save_trust(store, &root, &actual)?;
        Ok(actual)
    }
}

pub fn verify_project_trust(store: &Store, project_root: &Path) -> Result<TrustStatus, StoreError> {
    Ok(verified_project(store, project_root, false)?.0)
}

fn verified_project(
    store: &Store,
    project_root: &Path,
    load: bool,
) -> Result<(TrustStatus, Option<Policy>), StoreError> {
    let root = fs::canonicalize(project_root)?;
    let key = path_text(&root)?;
    let row = store
        .conn
        .query_row(
            "SELECT bundle_sha256,fast_fingerprint,CASE WHEN ?2 THEN policy_json END
         FROM trusted_projects WHERE workspace_root=?1",
            params![key, load],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, Option<String>>(2)?,
                ))
            },
        )
        .optional()?;
    let Some((approved, previous, cached)) = row else {
        return Ok((TrustStatus::Untrusted, None));
    };
    let files = scan(&root.join(".scargate"))?;
    let fast = fingerprint(&files);
    if previous == fast {
        if !load {
            return Ok((TrustStatus::Trusted, None));
        }
        if let Some(json) = cached {
            return Ok((TrustStatus::Trusted, Some(serde_json::from_str(&json)?)));
        }
    }

    // Never parse a fresh read after verification. On a cache hit use only
    // previously verified policy, even if an edit preserved size and mtime.
    let (actual, bytes) = bundle(&files)?;
    if actual != approved {
        return Ok((TrustStatus::UntrustedModified, None));
    }
    let policy = if load {
        Some(parse_policy(&files, bytes)?)
    } else {
        None
    };
    // Redacted rules would have different semantics. Never cache them.
    let cache = policy
        .as_ref()
        .map(sanitized_snapshot)
        .transpose()?
        .and_then(|(json, changed)| (!changed).then_some(json));
    // A trust-only refresh must not associate an old policy with the new fingerprint.
    store.conn.execute(
        "UPDATE trusted_projects SET fast_fingerprint=?1,policy_json=?2
         WHERE workspace_root=?3 AND bundle_sha256=?4",
        params![fast, cache, key, approved],
    )?;
    Ok((TrustStatus::Trusted, policy))
}

fn parse_policy(files: &[Entry], contents: Vec<Vec<u8>>) -> Result<Policy, StoreError> {
    parse_items(
        files
            .iter()
            .zip(&contents)
            .map(|(e, bytes)| (e.name.as_str(), bytes.as_slice())),
    )
}

pub fn document_items(name: &str, bytes: &[u8]) -> Result<Vec<Value>, StoreError> {
    let error = |reason| StoreError::Policy {
        path: name.into(),
        reason,
    };
    let mut value: Value = if name.ends_with(".toml") {
        let text = std::str::from_utf8(bytes).map_err(|e| error(e.to_string()))?;
        toml::from_str(text).map_err(|e| error(e.to_string()))?
    } else {
        serde_json::from_slice(bytes).map_err(|e| error(e.to_string()))?
    };
    let category = name.split('/').next().unwrap();
    if let Value::Object(fields) = &mut value {
        if fields.len() == 1 {
            if let Some(list) = fields.remove(category) {
                value = list;
            }
        }
    }
    Ok(match value {
        Value::Array(items) => items,
        single => vec![single],
    })
}

fn parse_items<'a>(files: impl Iterator<Item = (&'a str, &'a [u8])>) -> Result<Policy, StoreError> {
    let mut policy = Policy {
        gates: Vec::new(),
        playbooks: Vec::new(),
    };
    for (name, bytes) in files {
        let error = |reason| StoreError::Policy {
            path: name.into(),
            reason,
        };
        for item in document_items(name, bytes)? {
            let invalid = |e: serde_json::Error| error(e.to_string());
            if name.starts_with("gates/") {
                policy
                    .gates
                    .push(serde_json::from_value(item).map_err(invalid)?);
            } else {
                policy
                    .playbooks
                    .push(serde_json::from_value(item).map_err(invalid)?);
            }
        }
    }
    policy.validate()?;
    Ok(policy)
}

#[derive(Serialize, Deserialize)]
struct GlobalCache {
    fast_fingerprint: String,
    policy: Policy,
}

fn global_policy(dir: &Path, store: &Store) -> Result<Policy, StoreError> {
    let files = scan(dir)?;
    if files.is_empty() {
        return Ok(Policy {
            gates: Vec::new(),
            playbooks: Vec::new(),
        });
    }
    // Bind the single cache slot to its source, even when a caller reuses a
    // Store with another policy directory. Keep home paths out of the ledger.
    let mut hash = Sha256::new();
    let absolute;
    let dir = if dir.is_absolute() {
        dir
    } else {
        absolute = std::path::absolute(dir)?;
        &absolute
    };
    hash.update(path_text(dir)?.as_bytes());
    hash.update(fingerprint(&files));
    let fast_fingerprint = hex(hash);
    let cached: Option<String> = store
        .conn
        .query_row(
            "SELECT value FROM control_state WHERE key='global_policy'",
            [],
            |row| row.get(0),
        )
        .optional()?;
    if let Some(hit) = cached
        .as_deref()
        .and_then(|s| serde_json::from_str::<GlobalCache>(s).ok())
    {
        if hit.fast_fingerprint == fast_fingerprint {
            return Ok(hit.policy);
        }
    }
    let bytes = files.iter().map(Entry::read).collect::<Result<_, _>>()?;
    let cache = GlobalCache {
        fast_fingerprint,
        policy: parse_policy(&files, bytes)?,
    };
    // Never persist secrets or substitute redacted text into executable policy.
    let (json, changed) = sanitized_snapshot(&cache)?;
    if !changed {
        store.conn.execute(
            "INSERT INTO control_state(key,value,updated_at_ms) VALUES('global_policy',?1,?2)
             ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at_ms=excluded.updated_at_ms",
            params![json, now_ms()],
        )?;
    } else if cached.is_some() {
        store
            .conn
            .execute("DELETE FROM control_state WHERE key='global_policy'", [])?;
    }
    Ok(cache.policy)
}

pub fn load_effective_policy(
    global_dir: &Path,
    project_root: Option<&Path>,
    store: &Store,
) -> Result<EffectivePolicy, StoreError> {
    let mut policy = global_policy(global_dir, store)?;
    let global_gates = policy.gates.len();
    let global_playbooks = policy.playbooks.len();
    let mut project_trust = None;
    if let Some(root) = project_root {
        let (status, project) = verified_project(store, root, true)?;
        project_trust = Some(status);
        if let Some(project) = project {
            // The core resolves severity before policy order. Global rules
            // win ties and project exceptions remain local to their own gate.
            policy.gates.extend(project.gates);
            policy.playbooks.extend(project.playbooks);
            policy.validate_ids()?;
        }
    }
    let scope = |i, n| if i < n { Scope::Global } else { Scope::Project };
    let gate_scopes = policy
        .gates
        .iter()
        .enumerate()
        .map(|(i, g)| (g.id.clone(), scope(i, global_gates)))
        .collect();
    let playbook_scopes = policy
        .playbooks
        .iter()
        .enumerate()
        .map(|(i, b)| (b.id.clone(), scope(i, global_playbooks)))
        .collect();
    Ok(EffectivePolicy {
        policy,
        gate_scopes,
        playbook_scopes,
        global_playbooks,
        project_trust,
    })
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use scar_core::engine::evaluate_policy;
    use scar_core::schema::{ClientCapabilities, ClientId, Decision, EventKind, ValidationError};
    use tempfile::tempdir;

    use super::*;
    use crate::fixtures::*;

    fn write(dir: &Path, name: &str, content: impl AsRef<[u8]>) -> PathBuf {
        let path = dir.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, content).unwrap();
        path
    }

    #[test]
    fn digests_are_sorted_framed_and_include_both_policy_directories() {
        let a = tempdir().unwrap();
        let b = tempdir().unwrap();
        let inputs = [
            ("playbooks/z.json", "p"),
            ("gates/sub/g.toml", "g"),
            ("gates/a.json", "a"),
        ];
        for (path, bytes) in inputs {
            write(&a.path().join(".scargate"), path, bytes);
        }
        for (path, bytes) in inputs.into_iter().rev() {
            write(&b.path().join(".scargate"), path, bytes);
        }
        write(a.path(), ".scargate/gates/ignore.txt", "ignored");
        let first = compute_project_bundle_digest(a.path()).unwrap();
        for hash in [&first.bundle_sha256, &first.fast_fingerprint] {
            assert_eq!(hash.len(), 64);
            assert!(hash.bytes().all(|c| c.is_ascii_hexdigit()));
        }
        assert_eq!(
            first.bundle_sha256,
            compute_project_bundle_digest(b.path())
                .unwrap()
                .bundle_sha256
        );
        write(a.path(), ".scargate/playbooks/z.json", "q");
        assert_ne!(
            first.bundle_sha256,
            compute_project_bundle_digest(a.path())
                .unwrap()
                .bundle_sha256
        );
    }

    #[test]
    fn trust_refreshes_metadata_only_for_identical_contents_and_never_approves_tampering() {
        let root = tempdir().unwrap();
        let store = Store::open_in_memory().unwrap();
        let path = write(
            root.path(),
            ".scargate/gates/a.json",
            serde_json::to_vec(&gate("original")).unwrap(),
        );
        let verify = || verify_project_trust(&store, root.path()).unwrap();
        assert_eq!(verify(), TrustStatus::Untrusted);
        trust_project(&store, root.path()).unwrap();
        let fingerprint = || {
            store
                .conn
                .query_row("SELECT fast_fingerprint FROM trusted_projects", [], |r| {
                    r.get::<_, String>(0)
                })
                .unwrap()
        };
        let initial = fingerprint();
        let modified = fs::metadata(&path).unwrap().modified().unwrap();
        fs::File::options()
            .write(true)
            .open(&path)
            .unwrap()
            .set_modified(modified + Duration::from_secs(20))
            .unwrap();
        assert_eq!(verify(), TrustStatus::Trusted);
        assert_ne!(initial, fingerprint());
        let refreshed = fingerprint();
        fs::write(path, "{}").unwrap();
        assert_eq!(verify(), TrustStatus::UntrustedModified);
        assert_eq!(verify(), TrustStatus::UntrustedModified);
        assert_eq!(refreshed, fingerprint());
    }

    #[test]
    fn v1_global_cache_is_reparsed_even_when_metadata_is_unchanged() {
        let global = tempdir().unwrap();
        let store = Store::open_in_memory().unwrap();
        let dir = global.path();
        write(
            dir,
            "gates/a.json",
            serde_json::to_vec(&gate("actual")).unwrap(),
        );
        let expected = global_policy(dir, &store).unwrap();
        let mut old = Sha256::new();
        old.update(path_text(dir).unwrap().as_bytes());
        old.update(v1_fingerprint(dir));
        store
            .conn
            .execute(
                "UPDATE control_state SET value=json_set(value, '$.fast_fingerprint', ?1,
             '$.policy.gates[0].id', 'stale') WHERE key='global_policy'",
                [hex(old)],
            )
            .unwrap();
        assert_eq!(global_policy(dir, &store).unwrap(), expected);
        let writes = store.conn.total_changes();
        assert_eq!(global_policy(dir, &store).unwrap(), expected);
        assert_eq!(store.conn.total_changes(), writes);
    }

    fn v1_fingerprint(dir: &Path) -> String {
        let mut hash = Sha256::new();
        for file in scan(dir).unwrap() {
            hash_header(&mut hash, &file.name, file.size);
            hash.update(file.modified.to_be_bytes());
        }
        hex(hash)
    }

    #[test]
    fn v1_project_cache_refresh_preserves_approval_and_interventions() {
        let root = tempdir().unwrap();
        let dir = root.path().join(".scargate");
        let mut store = Store::open_in_memory().unwrap();
        let g = gate("approved");
        write(&dir, "gates/a.json", serde_json::to_vec(&g).unwrap());
        trust_project(&store, root.path()).unwrap();
        let expected = verified_project(&store, root.path(), true).unwrap();
        assert_eq!(expected.0, TrustStatus::Trusted);
        let input = crate::db::InterventionInput {
            gate: &g,
            evaluation: &evaluation(&g),
            playbook: None,
            elapsed_us: 10,
        };
        let id = store
            .record_event_and_intervention(
                ClientId::Claude,
                &event(EventKind::PreTool),
                Some(input),
            )
            .unwrap()
            .intervention_id
            .unwrap();
        let audit = store.get_intervention(id).unwrap().unwrap();
        let approval = || {
            store
                .conn
                .query_row(
                    "SELECT bundle_sha256,trusted_at_ms FROM trusted_projects",
                    [],
                    |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)),
                )
                .unwrap()
        };
        let original = approval();
        assert_eq!(original.0, PolicyFiles::read(&dir).unwrap().sha256());
        for verify_first in [false, true] {
            store
                .conn
                .execute(
                    "UPDATE trusted_projects SET fast_fingerprint=?1,
                 policy_json=json_set(policy_json, '$.gates[0].id', 'stale')",
                    [v1_fingerprint(&dir)],
                )
                .unwrap();
            if verify_first {
                assert_eq!(
                    verify_project_trust(&store, root.path()).unwrap(),
                    TrustStatus::Trusted
                );
            }
            assert_eq!(
                verified_project(&store, root.path(), true).unwrap(),
                expected
            );
            assert_eq!(approval(), original);
            assert_eq!(store.get_intervention(id).unwrap().unwrap(), audit);
        }
    }

    #[test]
    fn global_cache_uses_verified_bytes_and_refreshes_changed_sources() {
        let global = tempdir().unwrap();
        let store = Store::open_in_memory().unwrap();
        let path = write(
            global.path(),
            "gates/a.json",
            serde_json::to_vec(&gate("a")).unwrap(),
        );
        let load = || global_policy(global.path(), &store);
        let mtime = fs::metadata(&path).unwrap().modified().unwrap();
        assert_eq!(load().unwrap().gates[0].id, "a");
        let changes = store.conn.total_changes();
        fs::write(&path, serde_json::to_vec(&gate("b")).unwrap()).unwrap();
        let file = fs::File::options().write(true).open(&path).unwrap();
        file.set_modified(mtime).unwrap();
        assert_eq!(load().unwrap().gates[0].id, "a");
        assert_eq!(store.conn.total_changes(), changes);
        file.set_modified(mtime + Duration::from_secs(5)).unwrap();
        assert_eq!(load().unwrap().gates[0].id, "b");
        drop(file);
        let book = write(
            global.path(),
            "playbooks/help.toml",
            "id='fix'\nsteps=['Retry']\ntrigger={kind='pre_tool',tool='shell'}",
        );
        assert_eq!(load().unwrap().playbooks.len(), 1);
        fs::remove_file(book).unwrap();
        assert!(load().unwrap().playbooks.is_empty());
        fs::write(&path, "{}").unwrap();
        assert!(load().is_err());
        fs::remove_file(path).unwrap();
        assert!(load().unwrap().gates.is_empty());
    }

    #[test]
    fn sensitive_global_policy_is_neither_cached_nor_rewritten() {
        let global = tempdir().unwrap();
        let store = Store::open_in_memory().unwrap();
        let mut g = gate("a");
        g.message = "TOKEN=private-example".into();
        write(
            global.path(),
            "gates/a.json",
            serde_json::to_vec(&g).unwrap(),
        );
        assert_eq!(global_policy(global.path(), &store).unwrap().gates[0], g);
        let rows: i64 = store
            .conn
            .query_row(
                "SELECT COUNT(*) FROM control_state WHERE key='global_policy'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(rows, 0);
    }

    #[test]
    fn metadata_cache_hits_never_parse_unverified_replacement_bytes() {
        let global = tempdir().unwrap();
        let root = tempdir().unwrap();
        let store = Store::open_in_memory().unwrap();
        let file = write(
            root.path(),
            ".scargate/gates/a.json",
            serde_json::to_vec(&gate("a")).unwrap(),
        );
        let original = fs::metadata(&file).unwrap().modified().unwrap();
        trust_project(&store, root.path()).unwrap();
        let load = || load_effective_policy(global.path(), Some(root.path()), &store).unwrap();
        assert_eq!(load().policy().gates[0].id, "a");
        fs::write(&file, serde_json::to_vec(&gate("b")).unwrap()).unwrap();
        fs::File::options()
            .write(true)
            .open(&file)
            .unwrap()
            .set_modified(original)
            .unwrap();
        assert_eq!(
            verify_project_trust(&store, root.path()).unwrap(),
            TrustStatus::Trusted
        );
        assert_eq!(load().policy().gates[0].id, "a");
        trust_project(&store, root.path()).unwrap();
        assert_eq!(load().policy().gates[0].id, "b");
    }

    #[cfg(unix)]
    fn link_directory(target: &Path, link: &Path) {
        std::os::unix::fs::symlink(target, link).unwrap();
    }

    #[cfg(windows)]
    fn link_directory(target: &Path, link: &Path) {
        use std::os::windows::{fs::symlink_dir, process::CommandExt};
        if let Err(error) = symlink_dir(target, link) {
            assert_eq!(error.raw_os_error(), Some(1314), "{error}");
            // NTFS junctions require no Developer Mode and exercise the same reparse-point guard.
            let output = std::process::Command::new("cmd.exe")
                .args(["/D", "/C", "mklink", "/J"])
                .arg(link)
                .arg(target)
                .creation_flags(0x08000000)
                .output()
                .unwrap();
            assert!(output.status.success(), "{output:?}");
        }
    }

    #[test]
    #[cfg(any(unix, windows))]
    fn canonical_project_alias_is_trusted_but_an_internal_link_is_rejected() {
        let tmp = tempdir().unwrap();
        let store = Store::open_in_memory().unwrap();
        let root = tmp.path().join("repo");
        let alias = tmp.path().join("alias");
        let gates = root.join(".scargate").join("gates");
        let outside = tmp.path().join("outside");
        fs::create_dir_all(&gates).unwrap();
        fs::create_dir(&outside).unwrap();
        link_directory(&root, &alias);
        trust_project(&store, &alias).unwrap();
        assert_eq!(
            verify_project_trust(&store, &root).unwrap(),
            TrustStatus::Trusted
        );
        link_directory(&outside, &gates.join("link"));
        assert!(matches!(
            compute_project_bundle_digest(&root),
            Err(StoreError::Symlink(_))
        ));
        assert!(matches!(
            verify_project_trust(&store, &alias),
            Err(StoreError::Symlink(_))
        ));
        assert!(matches!(
            trust_project(&store, &root),
            Err(StoreError::Symlink(_))
        ));
    }

    #[test]
    #[cfg(unix)]
    fn dangling_file_links_are_rejected_before_extension_filtering() {
        let tmp = tempdir().unwrap();
        let gates = tmp.path().join(".scargate/gates");
        fs::create_dir_all(&gates).unwrap();
        std::os::unix::fs::symlink("missing", gates.join("ignored.txt")).unwrap();
        assert!(matches!(
            compute_project_bundle_digest(tmp.path()),
            Err(StoreError::Symlink(_))
        ));
    }

    #[test]
    fn project_rules_only_add_constraints_and_cannot_supply_global_recovery() {
        let global = tempdir().unwrap();
        let root = tempdir().unwrap();
        let store = Store::open_in_memory().unwrap();
        let dir = root.path().join(".scargate");
        let global_gate = gate("global");
        write(
            global.path(),
            "gates/main.toml",
            toml::to_string(&global_gate).unwrap(),
        );
        let mut project_gate = gate("local");
        project_gate.decision = Decision::Allow;
        write(
            &dir,
            "gates/local.json",
            serde_json::to_vec(&project_gate).unwrap(),
        );
        write(
            &dir,
            "playbooks/suggest.json",
            serde_json::to_vec(&book("injected")).unwrap(),
        );
        let load = || load_effective_policy(global.path(), Some(root.path()), &store);
        assert_eq!(load().unwrap().policy().gates.len(), 1);
        trust_project(&store, root.path()).unwrap();
        let effective = load().unwrap();
        assert_eq!(effective.gate_scope("global"), Some(Scope::Global));
        assert_eq!(effective.gate_scope("local"), Some(Scope::Project));
        assert_eq!(effective.playbook_scope("injected"), Some(Scope::Project));
        let caps = ClientCapabilities {
            client: ClientId::Claude,
            pre_ask: true,
            post_outcome: true,
            post_exit_code: false,
            post_stderr: true,
            post_tool_failure: true,
        };
        let e = event(EventKind::PreTool);
        let report = evaluate_policy(effective.policy(), &caps, &e, &[], None);
        assert_eq!(report.decision, Decision::Deny);
        assert_eq!(report.winning_gate.as_ref(), Some(&global_gate));
        let stats = HashMap::from([(
            "injected".into(),
            PlaybookStats {
                verified: 100,
                total: 100,
            },
        )]);
        let pick = |policy: &EffectivePolicy| {
            policy.select_playbook(&stats, &e, &global_gate, root.path())
        };
        assert!(pick(&effective).is_none());
        let no_stats =
            |_: &[&Playbook]| -> Result<_, StoreError> { panic!("unexpected stats query") };
        assert!(effective
            .select_playbook_with(&e, &global_gate, root.path(), no_stats)
            .unwrap()
            .is_none());
        write(
            global.path(),
            "playbooks/fix.toml",
            toml::to_string(&book("safe")).unwrap(),
        );
        assert_eq!(pick(&load().unwrap()).unwrap().playbook.id, "safe");
        assert_eq!(
            load()
                .unwrap()
                .select_playbook_with(&e, &global_gate, root.path(), no_stats)
                .unwrap()
                .unwrap()
                .id,
            "safe"
        );
        write(
            &dir,
            "gates/extra.json",
            serde_json::to_vec(&global_gate).unwrap(),
        );
        let modified = load().unwrap();
        assert_eq!(modified.project_trust, Some(TrustStatus::UntrustedModified));
        assert_eq!(modified.policy().gates.len(), 1);
        trust_project(&store, root.path()).unwrap();
        assert!(matches!(
            load(),
            Err(StoreError::Validation(ValidationError::Duplicate { .. }))
        ));
    }
}
