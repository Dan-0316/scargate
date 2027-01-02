use std::cell::{OnceCell, RefCell};
use std::collections::HashMap;
use std::ffi::OsString;
use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};

use globset::{GlobBuilder, GlobSet, GlobSetBuilder};
use serde::{Deserialize, Serialize};
use thiserror::Error;

use crate::shell::ShellDialect;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TargetClass {
    Workspace,
    Outside,
    Sink,
    Dynamic,
}

impl TargetClass {
    // Device names and expansions must never reach filesystem canonicalization.
    pub(crate) fn special(path: &str, dialect: ShellDialect, dynamic: bool) -> Option<Self> {
        use ShellDialect::*;
        let posix = !cfg!(windows) || matches!(dialect, Bash | Unknown);
        let windows = cfg!(windows) || matches!(dialect, Cmd | PowerShell);
        if posix && path == "/dev/null"
            || windows
                && (path.eq_ignore_ascii_case("nul") || path.eq_ignore_ascii_case(r"\\.\nul"))
            || dialect == PowerShell && dynamic && path.eq_ignore_ascii_case("$null")
        {
            Some(Self::Sink)
        } else {
            dynamic.then_some(Self::Dynamic)
        }
    }
}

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
    root: PathBuf,
    cwd: PathBuf,
    directories: OnceCell<(String, PathBuf)>,
    resolved: RefCell<HashMap<(String, OsString), CanonicalPath>>,
    #[cfg(test)]
    target_lookups: std::cell::Cell<usize>,
}

impl PathResolver {
    /// A relative cwd is interpreted from the workspace root.
    pub fn new(root: impl AsRef<Path>, cwd: impl AsRef<Path>) -> Result<Self, PathError> {
        let resolver = Self::lazy(root, cwd);
        resolver.directories()?;
        Ok(resolver)
    }

    /// One resolver per hook. Do not reuse cached paths across filesystem changes.
    pub fn lazy(root: impl AsRef<Path>, cwd: impl AsRef<Path>) -> Self {
        Self {
            root: root.as_ref().into(),
            cwd: cwd.as_ref().into(),
            directories: OnceCell::new(),
            resolved: RefCell::default(),
            #[cfg(test)]
            target_lookups: std::cell::Cell::new(0),
        }
    }

    fn directories(&self) -> Result<&(String, PathBuf), PathError> {
        if let Some(dirs) = self.directories.get() {
            return Ok(dirs);
        }
        let root = directory(&native_path(&self.root)?)?;
        let cwd = native_path(&self.cwd)?;
        let cwd = if cwd == Path::new(".") || (cwd.is_absolute() && cwd == self.root) {
            root.clone()
        } else {
            directory(&root.join(cwd))?
        };
        let root = path_key(&root)?;
        Ok(self.directories.get_or_init(|| (root, cwd)))
    }

    pub fn resolve(&self, target: impl AsRef<Path>) -> Result<CanonicalPath, PathError> {
        self.resolve_from("", target.as_ref())
    }

    /// Historical events can have a different cwd from the current invocation.
    pub(crate) fn resolve_from(
        &self,
        cwd: &str,
        target: &Path,
    ) -> Result<CanonicalPath, PathError> {
        let key = (cwd.to_owned(), target.as_os_str().to_owned());
        if let Some(resolved) = self.resolved.borrow().get(&key) {
            return Ok(resolved.clone());
        }
        let (root, base) = self.directories()?;
        let target = native_path(target)?;
        let path = if cwd.is_empty() {
            base.join(target)
        } else {
            Path::new(root)
                .join(native_path(Path::new(cwd))?)
                .join(target)
        };
        #[cfg(test)]
        self.target_lookups.set(self.target_lookups.get() + 1);
        let absolute = path_key(&resolve_target(&path)?)?;
        let resolved = CanonicalPath::from_root(root, absolute);
        self.resolved.borrow_mut().insert(key, resolved.clone());
        Ok(resolved)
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
    let absolute =
        std::path::absolute(normalize_slashes(text)).map_err(|source| PathError::Io {
            path: path.to_owned(),
            source,
        })?;
    canonical_prefix(&absolute)
}

fn canonical_prefix(path: &Path) -> Result<PathBuf, PathError> {
    let mut prefix = path;
    // Only literal operands reach here. Windows rejects '*' and '?' even for
    // missing files. Resolve links in the valid parent and keep the literal suffix.
    #[cfg(windows)]
    if let Some(index) = path.to_str().and_then(|text| text.find(['*', '?'])) {
        prefix = path
            .ancestors()
            .find(|parent| parent.as_os_str().len() <= index)
            .ok_or_else(|| PathError::InvalidPath(path.to_owned()))?;
    }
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
    includes: Patterns,
    excludes: Patterns,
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
        let matches = |set: &Patterns| {
            set.is_match(path.absolute()) || path.relative().is_some_and(|p| set.is_match(p))
        };
        matches(&self.includes) && !matches(&self.excludes)
    }
}

#[derive(Debug)]
enum Patterns {
    Simple(Vec<Vec<String>>),
    General(GlobSet),
}

impl Patterns {
    fn is_match(&self, path: &str) -> bool {
        match self {
            Self::General(set) => set.is_match(path),
            Self::Simple(patterns) if patterns.is_empty() => false,
            Self::Simple(patterns) => {
                let parts: Vec<_> = path.split('/').collect();
                patterns.iter().any(|pattern| {
                    wildcard(
                        pattern,
                        &parts,
                        |p| p == "**",
                        |p, part| {
                            // globset's '?' consumes one byte, including within UTF-8.
                            wildcard(
                                p.as_bytes(),
                                part.as_bytes(),
                                |&b| b == b'*',
                                |&p, &b| p == b'?' || p == b,
                            )
                        },
                    )
                })
            }
        }
    }
}

// '*' ranges over bytes within a segment, '**' over entire segments. Only
// the latest star can expand, so earlier choices are never revisited.
fn wildcard<P, T>(
    mut pattern: &[P],
    mut input: &[T],
    star: impl Fn(&P) -> bool,
    matches: impl Fn(&P, &T) -> bool,
) -> bool {
    // Anchor the suffix first so a long failing suffix is checked just once.
    while let Some(last) = pattern.last().filter(|p| !star(p)) {
        let Some(value) = input.last() else {
            return false;
        };
        if !matches(last, value) {
            return false;
        }
        pattern = &pattern[..pattern.len() - 1];
        input = &input[..input.len() - 1];
    }
    let (mut p, mut i) = (0, 0);
    let mut retry = None;
    while i < input.len() {
        if p < pattern.len() && star(&pattern[p]) {
            p += 1;
            if p == pattern.len() {
                return true;
            }
            retry = Some((p, i));
        } else if p < pattern.len() && matches(&pattern[p], &input[i]) {
            p += 1;
            i += 1;
        } else if let Some((next, start)) = &mut retry {
            *start += 1;
            p = *next;
            i = *start;
        } else {
            return false;
        }
    }
    pattern[p..].iter().all(star)
}

fn compile_globs<S: AsRef<str>>(patterns: &[S]) -> Result<Patterns, PathError> {
    let normalized = patterns
        .iter()
        .map(|p| normalize_glob(p.as_ref()))
        .collect::<Result<Vec<_>, _>>()?;
    if patterns
        .iter()
        .all(|p| !p.as_ref().contains(['[', ']', '{', '}', '\\']))
    {
        let simple = normalized
            .iter()
            .map(|s| {
                let mut parts: Vec<_> = s.split('/').map(str::to_owned).collect();
                parts.dedup_by(|a, b| a == "**" && b == "**");
                // A trailing '/**' requires the separator, even with an empty tail.
                if parts.len() > 1 && parts.last().is_some_and(|p| p == "**") {
                    parts.insert(parts.len() - 1, "*".to_owned());
                }
                parts
            })
            .collect();
        return Ok(Patterns::Simple(simple));
    }
    let mut builder = GlobSetBuilder::new();
    for normalized in normalized {
        builder.add(
            GlobBuilder::new(&normalized)
                .literal_separator(true)
                .backslash_escape(false)
                .build()?,
        );
    }
    Ok(Patterns::General(builder.build()?))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn simple_globs_agree_with_globset_on_relative_absolute_and_utf8_paths() {
        let patterns = [
            "**/.env*",
            "**/.env.example",
            "**/generated/**",
            "**/dist/**",
            "src/*.rs",
            "src/**/*.rs",
            "**",
            "a/**/b/**/c",
            "?",
            "??",
            "*.rs",
            "*",
            "/",
            "/**",
            "/src/**",
            "/**/src/*.rs",
            "C:/Work/**/.env",
            "//host/share/**/x",
            "a/**",
            "a/**/b",
            "a/**/**/b",
            "**/**",
            "/a/b",
            "a/?/b",
            "a/*/b",
            "a**b",
            "a*b*c*d",
            "*.??",
            "x*?",
            "foo/**/bar*",
            "**/*.tar.gz",
            "src/é/*",
            "A/B",
            "*/.env*",
            "*/*",
            "a/**/**",
            "a/./b",
            "lib/../src/*.rs",
            "a/**/b/**",
            "**/.ENV",
            "***",
            "src/**.rs",
            "**/a?b",
            "*ab*ab*e",
            "a/**/b/*/c",
            "**/x/**/x",
        ];
        let paths = [
            "",
            ".",
            "/",
            "a",
            "b",
            "é",
            "É",
            "äx",
            "src",
            "src/",
            "a/b",
            "a/x/b",
            "a/b/c",
            "a/x/b/y/c",
            "a/b/c/b/d/c",
            "a/x/y/b/c",
            "a/x/b/y/z/c",
            "a//b",
            "src/app.rs",
            "src/é/lib.rs",
            "SRC/È/FILE.RS",
            "/src/lib.rs",
            "/tmp/src/main.rs",
            ".env",
            ".ENV",
            ".env.example",
            "config/.env.local",
            "generated",
            "generated/",
            "dist/a.js",
            "a/dist/assets/x",
            "/dist",
            "/generated/file",
            "foo/bar",
            "foo/sub/bar.txt",
            "a.tar.gz",
            "a\nb",
            "\n",
            "a\n/é",
            "/a/b",
            "a/b/",
            "ab",
            "abcd",
            "aaaababe",
            "x/y/x",
            "C:/WORK/.env",
            "c:/work/src/.env",
            "//host/share/sub/x",
            "//host/share/x",
            r"Src\Lib.rs",
        ];
        for pattern in patterns {
            let fast = compile_globs(&[pattern]).unwrap();
            assert!(matches!(fast, Patterns::Simple(_)));
            let reference = GlobBuilder::new(&normalize_glob(pattern).unwrap())
                .literal_separator(true)
                .backslash_escape(false)
                .build()
                .unwrap()
                .compile_matcher();
            for path in paths {
                let key = slash_key(path);
                assert_eq!(
                    fast.is_match(&key),
                    reference.is_match(&key),
                    "{pattern:?} on {key:?}"
                );
            }
        }
        let other = compile_globs(&["**/.env*", "src/[ab].{rs,js}"]).unwrap();
        assert!(matches!(other, Patterns::General(_)));
        assert!(other.is_match("src/b.js") && other.is_match("d/.env"));
    }

    #[test]
    fn hook_resolves_each_target_once_across_policy_and_exception_checks() {
        use crate::engine::evaluate_policy;
        use crate::matcher::fixtures::shell;
        use crate::schema::{ClientCapabilities, ClientId, Decision, Policy};

        let policy: Policy =
            toml::from_str(include_str!("../../../eval/policies/gates.toml")).unwrap();
        let ws = tempdir().unwrap();
        let caps = ClientCapabilities {
            client: ClientId::Claude,
            pre_ask: true,
            post_outcome: true,
            post_exit_code: false,
            post_stderr: true,
            post_tool_failure: true,
        };
        for (command, decision, lookups) in [
            ("git status", Decision::Allow, 0),
            ("git status 2>/dev/null", Decision::Allow, 0),
            ("echo x > \"$LOG_FILE\"", Decision::Allow, 0),
            ("rm 'a*b'", Decision::Allow, 1),
            ("rm 'dir?/file'", Decision::Allow, 1),
            ("rm '.env*'", Decision::Deny, 1),
            ("echo x > NUL", Decision::Allow, usize::from(!cfg!(windows))),
            ("echo x > .env", Decision::Deny, 1),
            ("echo x > .env.example", Decision::Allow, 1),
        ] {
            let mut event = shell(1, command);
            event.cwd = ".".into();
            let resolver = PathResolver::lazy(ws.path(), ".");
            let report = evaluate_policy(&policy, &caps, &event, &[], Some(&resolver));
            assert_eq!(report.decision, decision);
            assert_eq!(resolver.target_lookups.get(), lookups);
            assert_eq!(resolver.directories.get().is_some(), lookups > 0);
        }
    }

    #[test]
    fn lazy_resolution_caches_only_successes_and_keeps_each_cwd_distinct() {
        let ws = tempdir().unwrap();
        let resolver = PathResolver::lazy(ws.path(), ".");
        assert!(resolver.directories.get().is_none());
        for target in [".env", ".env.example"] {
            for _ in 0..4 {
                let path = resolver.resolve_from(".", Path::new(target)).unwrap();
                assert_eq!(path.relative(), Some(target));
            }
        }
        assert_eq!(resolver.resolved.borrow().len(), 2);
        assert_eq!(
            resolver
                .resolve_from("sub", Path::new(".env"))
                .unwrap()
                .relative(),
            Some("sub/.env")
        );
        assert!(resolver.resolve("").is_err());
        assert_eq!(resolver.resolved.borrow().len(), 3);
        let missing = ws.path().join("missing");
        let later = PathResolver::lazy(&missing, ".");
        assert!(later.resolve(".env").is_err());
        fs::create_dir(missing).unwrap();
        assert!(later.resolve(".env").is_ok());
    }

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
        assert!(PathMatcher::new(&[absolute], &[])
            .unwrap()
            .is_match(&outside));
    }

    #[test]
    fn globs_normalize_separators_and_distinguish_one_level_from_recursive() {
        let ws = tempdir().unwrap();
        let paths = PathResolver::new(ws.path(), ".").unwrap();
        let path = paths.resolve(r"src\sub\main.rs").unwrap();
        assert_eq!(path.relative(), Some("src/sub/main.rs"));
        assert!(!path.absolute().contains('\\'));
        assert!(PathMatcher::new(&[r".\tmp\..\src\**\*.rs"], &[])
            .unwrap()
            .is_match(&path));
        assert!(!PathMatcher::new(&["src/*.rs"], &[])
            .unwrap()
            .is_match(&path));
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
            assert!(!PathMatcher::new(&[absolute.as_str()], &[relative])
                .unwrap()
                .is_match(&sample));
            assert!(!PathMatcher::new(&[relative], &[absolute.as_str()])
                .unwrap()
                .is_match(&sample));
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
        assert!(matches!(
            paths.resolve(r"C:foo"),
            Err(PathError::InvalidPath(_))
        ));
        let root = fs::canonicalize(ws.path()).unwrap();
        let absolute = format!(r"{}\missing\..\.ENV", root.display());
        assert_eq!(
            paths.resolve(absolute).unwrap(),
            paths.resolve(".env").unwrap()
        );
    }

    #[cfg(any(unix, windows))]
    #[test]
    fn symlinked_parent_resolves_existing_and_missing_targets_outside_workspace() {
        let tmp = tempdir().unwrap();
        let root = tmp.path().join("repo");
        let external = tmp.path().join("other").join("sub");
        fs::create_dir(&root).unwrap();
        fs::create_dir_all(&external).unwrap();
        fs::write(external.join(".env"), b"").unwrap();
        let link = root.join("link");
        #[cfg(unix)]
        std::os::unix::fs::symlink(&external, &link).unwrap();
        #[cfg(windows)]
        if let Err(error) = std::os::windows::fs::symlink_dir(&external, &link) {
            use std::os::windows::process::CommandExt;
            assert_eq!(error.raw_os_error(), Some(1314), "{error}");
            // A junction permits the same parent-resolution assertions without Developer Mode.
            let output = std::process::Command::new("cmd.exe")
                .args(["/D", "/C", "mklink", "/J"])
                .arg(&link)
                .arg(&external)
                .creation_flags(0x08000000)
                .output()
                .unwrap();
            assert!(output.status.success(), "{output:?}");
        }
        let paths = PathResolver::new(&root, ".").unwrap();
        let mut write = crate::matcher::fixtures::shell(1, "echo x > link/missing.txt");
        write.workspace_root = root.to_str().unwrap().into();
        write.cwd = ".".into();
        write.classify_targets(Some(&paths));
        assert_eq!(write.target_classes, [Some(TargetClass::Outside)]);
        // Replaying without the original filesystem must not turn an outside write into a reset.
        assert_eq!(
            crate::matcher::matches_event_spec(
                &crate::schema::EventSpec::WORKSPACE_WRITE,
                &write,
                None
            ),
            crate::schema::TriState::NotMatched
        );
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
        assert_eq!(
            paths.resolve("link/../.env").unwrap().relative(),
            Some(".env")
        );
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
