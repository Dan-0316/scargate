use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};

use globset::{GlobBuilder, GlobSet, GlobSetBuilder};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum PathError {
    #[error("empty, ambiguous or non-UTF-8 path: {0:?}")]
    InvalidPath(PathBuf),
    #[error("cannot resolve {path:?}: {source}")]
    Io {
        path: PathBuf,
        #[source]
        source: io::Error,
    },
    #[error("at least one include glob is required")]
    MissingInclude,
    #[error("invalid path glob: {0:?}")]
    InvalidGlob(String),
    #[error(transparent)]
    Glob(#[from] globset::Error),
}

/// Matching keys only. Outside the workspace there is no relative alias.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CanonicalPath {
    absolute: String,
    relative: Option<String>,
}

impl CanonicalPath {
    pub fn absolute(&self) -> &str {
        &self.absolute
    }

    pub fn relative(&self) -> Option<&str> {
        self.relative.as_deref()
    }

    fn from_root(root: &str, absolute: String) -> Self {
        let relative = absolute
            .strip_prefix(root.trim_end_matches('/'))
            .and_then(|tail| match tail {
                "" | "/" => Some("."),
                _ => tail.strip_prefix('/'),
            })
            .map(str::to_owned);
        Self { absolute, relative }
    }

    /// Offline transcripts can contain paths for a different OS or a deleted workspace.
    pub(crate) fn lexical(root: &str, cwd: &str, target: &str) -> Result<Self, PathError> {
        fn join(base: &str, child: &str) -> String {
            let child = slash_key(child);
            if base.is_empty()
                || child.starts_with('/')
                || child.as_bytes().get(1..3) == Some(b":/")
            {
                child
            } else {
                format!("{}/{child}", base.trim_end_matches('/'))
            }
        }
        if target.is_empty() || target.contains('\0') {
            return Err(PathError::InvalidPath(target.into()));
        }
        let root = slash_key(root);
        let cwd = join(&root, cwd);
        let absolute = normalize_glob(&join(&cwd, target))?;
        let base = if root.is_empty() { &cwd } else { &root };
        Ok(Self::from_root(base, absolute))
    }
}

/// Filesystem access is confined to resolution. Matching only needs the resulting keys.
#[derive(Debug)]
pub struct PathResolver {
    root: String,
    cwd: PathBuf,
}

impl PathResolver {
    /// A relative cwd is interpreted from the workspace root.
    pub fn new(root: impl AsRef<Path>, cwd: impl AsRef<Path>) -> Result<Self, PathError> {
        let root = directory(&native_path(root.as_ref())?)?;
        let cwd = native_path(cwd.as_ref())?;
        let cwd = if cwd == Path::new(".") {
            root.clone()
        } else {
            directory(&root.join(cwd))?
        };
        let root = path_key(&root)?;
        Ok(Self { root, cwd })
    }

    pub fn resolve(&self, target: impl AsRef<Path>) -> Result<CanonicalPath, PathError> {
        self.resolve_from("", target.as_ref())
    }

    /// Historical events can have a different cwd from the current invocation.
    pub(crate) fn resolve_from(&self, cwd: &str, target: &Path) -> Result<CanonicalPath, PathError> {
        let target = native_path(target)?;
        let path = if cwd.is_empty() {
            self.cwd.join(target)
        } else {
            Path::new(&self.root)
                .join(native_path(Path::new(cwd))?)
                .join(target)
        };
        let absolute = path_key(&resolve_target(&path)?)?;
        Ok(CanonicalPath::from_root(&self.root, absolute))
    }
}

fn native_path(path: &Path) -> Result<PathBuf, PathError> {
    let text = path
        .to_str()
        .filter(|s| !s.is_empty() && !s.contains('\0'))
        .ok_or_else(|| PathError::InvalidPath(path.to_owned()))?;
    let native = if cfg!(windows) {
        PathBuf::from(text.replace('/', "\\"))
    } else {
        PathBuf::from(text.replace('\\', "/"))
    };
    // A drive-relative path such as C:foo depends on hidden per-drive process state.
    if matches!(native.components().next(), Some(Component::Prefix(_))) && !native.is_absolute() {
        return Err(PathError::InvalidPath(native));
    }
    Ok(native)
}

fn directory(path: &Path) -> Result<PathBuf, PathError> {
    let resolved = fs::canonicalize(path).map_err(|source| PathError::Io {
        path: path.to_owned(),
        source,
    })?;
    if !resolved.is_dir() {
        return Err(PathError::InvalidPath(resolved));
    }
    Ok(resolved)
}

// Resolve "link/.." in filesystem order on Unix. Win32 removes ".." lexically.
#[cfg(not(windows))]
fn resolve_target(path: &Path) -> Result<PathBuf, PathError> {
    if !path.components().any(|part| part == Component::ParentDir) {
        return canonical_prefix(path);
    }
    let mut current = PathBuf::new();
    for part in path.components() {
        if part == Component::ParentDir {
            current = canonical_prefix(&current)?;
            current.pop();
        } else {
            current.push(part);
        }
    }
    canonical_prefix(&current)
}

#[cfg(windows)]
fn resolve_target(path: &Path) -> Result<PathBuf, PathError> {
    // absolute() otherwise leaves verbatim inputs untouched, including dot segments.
    let text = path
        .to_str()
        .ok_or_else(|| PathError::InvalidPath(path.to_owned()))?;
    let absolute = std::path::absolute(normalize_slashes(text)).map_err(|source| PathError::Io {
        path: path.to_owned(),
        source,
    })?;
    canonical_prefix(&absolute)
}

fn canonical_prefix(path: &Path) -> Result<PathBuf, PathError> {
    let mut prefix = path;
    loop {
        match fs::canonicalize(prefix) {
            Ok(mut resolved) => {
                if prefix != path {
                    if !resolved.is_dir() {
                        return Err(PathError::InvalidPath(resolved));
                    }
                    resolved.push(path.strip_prefix(prefix).expect("ancestor of input"));
                }
                return Ok(resolved);
            }
            Err(source) => {
                // A dangling link is an existing entry, not a safe missing suffix.
                if source.kind() == io::ErrorKind::NotFound
                    && fs::symlink_metadata(prefix)
                        .is_err_and(|e| e.kind() == io::ErrorKind::NotFound)
                {
                    if let Some(parent) = prefix.parent() {
                        prefix = parent;
                        continue;
                    }
                }
                return Err(PathError::Io {
                    path: prefix.to_owned(),
                    source,
                });
            }
        }
    }
}

fn path_key(path: &Path) -> Result<String, PathError> {
    let text = path
        .to_str()
        .ok_or_else(|| PathError::InvalidPath(path.to_owned()))?;
    Ok(slash_key(text))
}

fn normalize_slashes(text: &str) -> String {
    let slash = text.replace('\\', "/");
    // Windows canonicalize returns verbatim paths, including the UNC variant.
    if let Some(unc) = slash.strip_prefix("//?/UNC/") {
        format!("//{unc}")
    } else if let Some(disk) = slash.strip_prefix("//?/") {
        disk.to_owned()
    } else {
        slash
    }
}

fn slash_key(text: &str) -> String {
    let key = normalize_slashes(text);
    if cfg!(windows) {
        key.to_lowercase()
    } else {
        key
    }
}

pub(crate) fn marker_key(marker: &str) -> Result<String, PathError> {
    let key = slash_key(marker);
    let parts: Vec<_> = key.split('/').filter(|p| !matches!(*p, "" | ".")).collect();
    if key.starts_with('/')
        || key.contains([':', '\0'])
        || parts.is_empty()
        || parts.contains(&"..")
    {
        return Err(PathError::InvalidPath(marker.into()));
    }
    Ok(parts.join("/"))
}

fn normalize_glob(pattern: &str) -> Result<String, PathError> {
    let key = slash_key(pattern);
    let (anchor, protected) = if key.starts_with("//") {
        ("//", 2)
    } else if key.starts_with('/') {
        ("/", 0)
    } else if key.as_bytes().get(1..3) == Some(b":/") {
        (&key[..3], 0)
    } else {
        ("", 0)
    };

    let mut parts = Vec::new();
    for part in key[anchor.len()..].split('/') {
        match part {
            "" | "." => {}
            ".." if parts.len() > protected => {
                parts.pop();
            }
            ".." if anchor.is_empty() => return Err(PathError::InvalidGlob(pattern.to_owned())),
            ".." => {}
            _ => parts.push(part),
        }
    }
    let normalized = format!("{anchor}{}", parts.join("/"));
    if normalized.trim().is_empty() || normalized.contains('\0') {
        return Err(PathError::InvalidGlob(pattern.to_owned()));
    }
    Ok(normalized)
}

#[derive(Debug)]
pub struct PathMatcher {
    includes: GlobSet,
    excludes: GlobSet,
}

impl PathMatcher {
    pub fn new<S: AsRef<str>>(includes: &[S], excludes: &[S]) -> Result<Self, PathError> {
        if includes.is_empty() {
            return Err(PathError::MissingInclude);
        }
        Ok(Self {
            includes: compile_globs(includes)?,
            excludes: compile_globs(excludes)?,
        })
    }

    pub fn is_match(&self, path: &CanonicalPath) -> bool {
        let matches = |set: &GlobSet| {
            set.is_match(path.absolute()) || path.relative().is_some_and(|p| set.is_match(p))
        };
        matches(&self.includes) && !matches(&self.excludes)
    }
}

fn compile_globs<S: AsRef<str>>(patterns: &[S]) -> Result<GlobSet, PathError> {
    let mut builder = GlobSetBuilder::new();
    for pattern in patterns {
        let normalized = normalize_glob(pattern.as_ref())?;
        builder.add(
            GlobBuilder::new(&normalized)
                .literal_separator(true)
                .backslash_escape(false)
                .build()?,
        );
    }
    Ok(builder.build()?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn traversal_uses_tool_cwd_and_collapses_missing_segments() {
        let ws = tempdir().unwrap();
        fs::create_dir(ws.path().join("src")).unwrap();
        let paths = PathResolver::new(ws.path(), "src").unwrap();
        let path = paths.resolve(r".\build\../..//.env").unwrap();
        assert_eq!(path.relative(), Some(".env"));
        assert_eq!(path, paths.resolve(ws.path().join(".env")).unwrap());
        assert_eq!(paths.resolve("..").unwrap().relative(), Some("."));
        assert!(PathMatcher::new(&[".env"], &[]).unwrap().is_match(&path));
    }

    #[test]
    fn sibling_with_shared_prefix_has_only_an_absolute_key() {
        let tmp = tempdir().unwrap();
        let root = tmp.path().join("repo");
        fs::create_dir(&root).unwrap();
        let paths = PathResolver::new(&root, ".").unwrap();
        let outside = paths.resolve("../repo-other/.env").unwrap();
        assert_eq!(outside.relative(), None);
        assert!(!PathMatcher::new(&[".env"], &[]).unwrap().is_match(&outside));
        let absolute = globset::escape(outside.absolute());
        assert!(PathMatcher::new(&[absolute], &[]).unwrap().is_match(&outside));
    }

    #[test]
    fn globs_normalize_separators_and_distinguish_one_level_from_recursive() {
        let ws = tempdir().unwrap();
        let paths = PathResolver::new(ws.path(), ".").unwrap();
        let path = paths.resolve(r"src\sub\main.rs").unwrap();
        assert_eq!(path.relative(), Some("src/sub/main.rs"));
        assert!(!path.absolute().contains('\\'));
        assert!(PathMatcher::new(&[r".\tmp\..\src\**\*.rs"], &[]).unwrap().is_match(&path));
        assert!(!PathMatcher::new(&["src/*.rs"], &[]).unwrap().is_match(&path));
    }

    #[test]
    fn exclusions_win_across_absolute_and_relative_names() {
        let ws = tempdir().unwrap();
        let paths = PathResolver::new(ws.path(), ".").unwrap();
        let secrets = PathMatcher::new(&["**/.env*"], &[r"**\.env.example"]).unwrap();
        for dir in ["", "config/"] {
            for name in [".env", ".env.local", ".env.example.bak"] {
                assert!(secrets.is_match(&paths.resolve(format!("{dir}{name}")).unwrap()));
            }
            let sample = paths.resolve(format!("{dir}.env.example")).unwrap();
            assert!(!secrets.is_match(&sample));
            let relative = sample.relative().unwrap();
            let absolute = globset::escape(sample.absolute());
            assert!(!PathMatcher::new(&[absolute.as_str()], &[relative]).unwrap().is_match(&sample));
            assert!(!PathMatcher::new(&[relative], &[absolute.as_str()]).unwrap().is_match(&sample));
        }
    }

    #[test]
    fn case_follows_the_host_policy() {
        let ws = tempdir().unwrap();
        let paths = PathResolver::new(ws.path(), ".").unwrap();
        let path = paths.resolve(r"Src\É\.ENV").unwrap();
        let include = PathMatcher::new(&["src/é/.env"], &[]).unwrap();
        assert_eq!(include.is_match(&path), cfg!(windows));
        let exclude = PathMatcher::new(&["**/*"], &[r"src\é\.env"]).unwrap();
        assert_eq!(exclude.is_match(&path), !cfg!(windows));
    }

    #[test]
    fn windows_verbatim_prefixes_preserve_drive_and_share_roots() {
        assert_eq!(slash_key(r"\\?\C:\work\.env"), slash_key("C:/work/.env"));
        assert_eq!(
            normalize_glob(r"\\?\UNC\server\repo\..\src\*").unwrap(),
            "//server/repo/src/*"
        );
        assert_eq!(normalize_glob(r"C:\..\*.rs").unwrap(), slash_key("C:/*.rs"));
    }

    #[test]
    fn invalid_inputs_and_broken_patterns_are_errors() {
        let ws = tempdir().unwrap();
        let paths = PathResolver::new(ws.path(), ".").unwrap();
        assert!(paths.resolve("").is_err());
        assert!(paths.resolve("bad\0name").is_err());
        assert!(PathMatcher::new(&[], &["*"]).is_err());
        for pattern in [" ", "[", "../.env", "a/..", "bad\0glob"] {
            assert!(PathMatcher::new(&[pattern], &[]).is_err(), "{pattern:?}");
        }
        assert!(PathMatcher::new(&["*"], &["["]).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn drive_relative_input_is_ambiguous_but_absolute_input_is_stable() {
        let ws = tempdir().unwrap();
        let paths = PathResolver::new(ws.path(), ".").unwrap();
        assert!(matches!(paths.resolve(r"C:foo"), Err(PathError::InvalidPath(_))));
        let root = fs::canonicalize(ws.path()).unwrap();
        let absolute = format!(r"{}\missing\..\.ENV", root.display());
        assert_eq!(paths.resolve(absolute).unwrap(), paths.resolve(".env").unwrap());
    }

    #[cfg(any(unix, windows))]
    #[test]
    fn symlinked_parent_resolves_existing_and_missing_targets_outside_workspace() {
        #[cfg(unix)]
        use std::os::unix::fs::symlink as link_dir;
        #[cfg(windows)]
        use std::os::windows::fs::symlink_dir as link_dir;

        let tmp = tempdir().unwrap();
        let root = tmp.path().join("repo");
        let external = tmp.path().join("other/sub");
        fs::create_dir(&root).unwrap();
        fs::create_dir_all(&external).unwrap();
        fs::write(external.join(".env"), b"").unwrap();
        let link = root.join("link");
        if let Err(error) = link_dir(&external, &link) {
            #[cfg(windows)]
            if error.raw_os_error() == Some(1314) {
                eprintln!("symlink test requires Developer Mode or SeCreateSymbolicLinkPrivilege");
                return;
            }
            panic!("{error}");
        }
        let paths = PathResolver::new(&root, ".").unwrap();
        for tail in [".env", "missing/deep/.env"] {
            let actual = paths.resolve(link.join(tail)).unwrap();
            assert_eq!(actual, paths.resolve(external.join(tail)).unwrap());
            assert_eq!(actual.relative(), None);
        }
        #[cfg(unix)]
        assert_eq!(
            paths.resolve("link/../.env").unwrap(),
            paths.resolve("../other/.env").unwrap()
        );
        #[cfg(windows)]
        assert_eq!(paths.resolve("link/../.env").unwrap().relative(), Some(".env"));
    }

    #[cfg(unix)]
    #[test]
    fn file_links_resolve_and_dangling_links_fail_closed() {
        use std::os::unix::fs::symlink;

        let ws = tempdir().unwrap();
        let paths = PathResolver::new(ws.path(), ".").unwrap();
        let file = ws.path().join(".env");
        symlink(".env", ws.path().join("alias")).unwrap();
        assert!(matches!(paths.resolve("alias"), Err(PathError::Io { .. })));
        fs::write(file, b"").unwrap();
        assert_eq!(paths.resolve("alias").unwrap().relative(), Some(".env"));
    }
}
