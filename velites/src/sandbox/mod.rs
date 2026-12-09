//! OS-level filesystem sandbox for the `bash` tool (design §5, M4.5).
//!
//! The read/write tools already canonicalize paths in-process; this module is
//! the second layer: the bash child (and everything it forks) is wrapped in an
//! OS sandbox so a prompt-level mistake cannot scan or mutate the host.
//!
//! Backends:
//!
//! - macOS: `sandbox-exec` with a seatbelt profile generated at startup
//!   (`deny default`; reads allowed for system paths + cwd/session/skills +
//!   the probed python3 venv root and install prefix, writes only for
//!   cwd/session/$TMPDIR//tmp plus /dev).
//! - Linux: `bubblewrap` (selective read-only binds: system paths + skill
//!   dirs + the probed python3 roots; read-write binds for
//!   cwd/session/$TMPDIR, tmpfs on /tmp; a private pid namespace with its
//!   own /proc and, unless network is explicitly allowed, a private network
//!   namespace — one argv builder for the bash tool and `sandbox wrap`).
//!
//! Network is denied by default on both platforms for both callers (#715);
//! the bash tool opts in via `--allow-network`, `sandbox wrap` via its own
//! `--allow-network`.
//!
//! Fail-closed: [`Sandbox::new`] probes the backend and returns an error when
//! it is unavailable; the harness refuses to start instead of degrading to an
//! unsandboxed run. The only escape hatch is the explicit `--no-sandbox` flag.

use std::path::{Path, PathBuf};

#[cfg_attr(target_os = "macos", allow(unused_imports))]
use anyhow::{anyhow, Context};

mod macos;

#[cfg(any(target_os = "macos", test))]
use macos::ancestor_list_only;

#[cfg(target_os = "macos")]
use macos::{macos_system_read_paths, probe_macos, seatbelt_profile_opts};

/// OS-level filesystem sandbox wrapping the bash tool's child process.
pub struct Sandbox {
    backend: Backend,
}

enum Backend {
    /// macOS seatbelt profile text, passed to `sandbox-exec -p`.
    #[cfg(target_os = "macos")]
    Seatbelt(String),
    /// Linux bubblewrap policy (same namespace isolation for both callers).
    #[cfg(target_os = "linux")]
    Bwrap(BwrapPolicy),
}

/// Linux bubblewrap policy: selective read-only binds, read-write binds, a
/// private pid namespace, and a private network namespace unless allowed.
/// The bash tool and `sandbox wrap` share it (#922 R-1, #715): they differ
/// only in WHICH roots are bound, never in the namespace isolation.
#[cfg(target_os = "linux")]
struct BwrapPolicy {
    read_only: Vec<PathBuf>,
    read_write: Vec<PathBuf>,
    allow_network: bool,
}

/// Which caller is building the sandbox: the bash tool or the generic
/// `sandbox wrap` subcommand (they differ in the roots they whitelist).
#[derive(Clone, Copy, PartialEq, Eq)]
enum SandboxMode {
    BashTool,
    Wrap,
}

/// Extra policy knobs for `velites sandbox wrap` (generic command wrapping,
/// e.g. the custom node code child): the bash tool keeps its own fixed
/// policy via [`Sandbox::new`].
#[derive(Default)]
pub struct WrapOptions {
    /// Additional read-write roots (canonicalized at build time).
    pub read_write: Vec<PathBuf>,
    /// Additional read-only roots (canonicalized at build time).
    pub read_only: Vec<PathBuf>,
    /// Outbound+inbound network is denied by default (macOS: no network rule
    /// in the seatbelt profile; Linux: `--unshare-net`); this flag allows it.
    pub allow_network: bool,
    /// Directories whose LISTING is allowed without making their contents
    /// readable (seatbelt `literal`-only read-data): Python's import system
    /// lists each PYTHONPATH entry, so the parents of read roots need this.
    /// Linux needs nothing: bwrap creates the bind parents in the namespace.
    pub list_only: Vec<PathBuf>,
}

impl Sandbox {
    /// Collect the allowed paths and probe the platform backend.
    ///
    /// `cwd` is the job directory (read-write), `session_dir` the
    /// `--session-dir` (read-write), `skill_dirs` the explicit `--skill`
    /// directories (read-only). Network is denied unless `allow_network`
    /// (the harness `--allow-network` flag, #715).
    pub fn new(
        cwd: &Path,
        session_dir: Option<&Path>,
        skill_dirs: &[PathBuf],
        allow_network: bool,
    ) -> anyhow::Result<Self> {
        Self::new_with_material(cwd, session_dir, skill_dirs, None, allow_network)
    }

    /// Add exactly one material file to the read-only roots, never its cache parent.
    pub fn new_with_material(
        cwd: &Path,
        session_dir: Option<&Path>,
        skill_dirs: &[PathBuf],
        material: Option<&Path>,
        allow_network: bool,
    ) -> anyhow::Result<Self> {
        let mut read_write = collect_read_write(cwd, session_dir)?;
        let mut read_only = skill_dirs.to_vec();
        if let Some(path) = material {
            read_only.push(crate::material::read_only_root(path, &mut read_write)?);
        }
        let options = WrapOptions {
            read_only,
            allow_network,
            ..WrapOptions::default()
        };
        Self::build(read_write, &options, SandboxMode::BashTool)
    }

    /// Wrap an arbitrary command (the `sandbox wrap` subcommand): `cwd` is
    /// read-write, everything else comes from `options`. Fail-closed like
    /// [`Sandbox::new`]: an unavailable backend is an error, never a
    /// degrading to an unsandboxed run.
    pub fn for_wrap(cwd: &Path, options: &WrapOptions) -> anyhow::Result<Self> {
        let mut read_write = collect_read_write(cwd, None)?;
        for dir in &options.read_write {
            let canonical = dir.canonicalize().with_context(|| {
                format!("failed to canonicalize write root `{}`", dir.display())
            })?;
            if !read_write.contains(&canonical) {
                read_write.push(canonical);
            }
        }
        Self::build(read_write, options, SandboxMode::Wrap)
    }

    #[cfg(target_os = "macos")]
    fn build(
        read_write: Vec<PathBuf>,
        options: &WrapOptions,
        mode: SandboxMode,
    ) -> anyhow::Result<Self> {
        probe_macos()?;
        let mut read_only = macos_system_read_paths();
        let mut skill_roots = Vec::new();
        for dir in &options.read_only {
            let canonical = dir
                .canonicalize()
                .with_context(|| format!("failed to canonicalize read root `{}`", dir.display()))?;
            read_only.push(canonical.clone());
            skill_roots.push(canonical);
        }
        // Design §8: python3 must run inside the sandbox (skill scripts).
        // uv/Homebrew interpreters live outside the system read list and
        // load libpython via @rpath from their install prefix, and a venv
        // python dies at startup when pyvenv.cfg is unreadable — whitelist
        // both READ-ONLY. A failed probe is silently skipped (system
        // pythons are covered by macos_system_read_paths already).
        let mut python_roots = Vec::new();
        for root in python_read_roots() {
            if !read_only.contains(&root) {
                read_only.push(root.clone());
                python_roots.push(root);
            }
        }
        let mut list_only = Vec::new();
        match mode {
            SandboxMode::Wrap => {
                for root in options.read_only.iter().chain(options.read_write.iter()) {
                    if let Some(parent) = root.parent() {
                        if !list_only.contains(&parent.to_path_buf()) {
                            list_only.push(parent.to_path_buf());
                        }
                    }
                }
            }
            // The bash tool grants the whole ANCESTOR CHAIN of every
            // whitelist root list-only: without it a sandboxed `ls` of a
            // parent dir fails (or looks empty), which misleads the agent
            // into believing the roots do not exist (2026-08-10 incident:
            // EPERM swallowed by 2>/dev/null read as "missing skill dir",
            // triggering a `find /` full-disk scan).
            SandboxMode::BashTool => {
                for root in skill_roots
                    .iter()
                    .chain(&python_roots)
                    .chain(read_write.iter())
                {
                    ancestor_list_only(root, &read_only, &read_write, &mut list_only);
                }
            }
        }
        Ok(Self {
            backend: Backend::Seatbelt(seatbelt_profile_opts(
                &read_only,
                &read_write,
                &list_only,
                options.allow_network,
                // Wrap mode confines signals to the sandboxed process itself;
                // the bash tool keeps the global allow it has always had.
                mode == SandboxMode::Wrap,
            )),
        })
    }

    #[cfg(target_os = "linux")]
    fn build(
        read_write: Vec<PathBuf>,
        options: &WrapOptions,
        mode: SandboxMode,
    ) -> anyhow::Result<Self> {
        probe_linux()?;
        let mut read_only = Vec::new();
        for dir in &options.read_only {
            read_only.push(dir.canonicalize().with_context(|| {
                format!("failed to canonicalize read root `{}`", dir.display())
            })?);
        }
        if mode == SandboxMode::BashTool {
            // Design §8: python3 must run inside the sandbox. With selective
            // binds an interpreter outside the system roots (uv/Homebrew
            // prefix, venv) no longer starts — whitelist the probed roots
            // read-only, same as macOS. A failed probe is silently skipped.
            for root in python_read_roots() {
                if !read_only.contains(&root) {
                    read_only.push(root);
                }
            }
        }
        let policy = BwrapPolicy {
            read_only,
            read_write,
            allow_network: options.allow_network,
        };
        if mode == SandboxMode::BashTool {
            probe_bwrap_policy(&policy)?;
        }
        Ok(Self {
            backend: Backend::Bwrap(policy),
        })
    }

    #[cfg(not(any(target_os = "macos", target_os = "linux")))]
    fn build(
        read_write: Vec<PathBuf>,
        options: &WrapOptions,
        _mode: SandboxMode,
    ) -> anyhow::Result<Self> {
        let _ = (read_write, options);
        Err(anyhow!(
            "no filesystem sandbox backend on this platform (supported: macOS seatbelt, Linux bubblewrap)"
        ))
    }

    /// Wrap an argv (e.g. `["bash", "-c", command]`) in the sandbox.
    /// Returns `(program, argv)` to spawn.
    pub fn wrap(&self, inner: &[String]) -> (String, Vec<String>) {
        match &self.backend {
            #[cfg(target_os = "macos")]
            Backend::Seatbelt(profile) => {
                let mut argv = vec!["-p".to_string(), profile.clone()];
                argv.extend(inner.iter().cloned());
                ("sandbox-exec".to_string(), argv)
            }
            #[cfg(target_os = "linux")]
            Backend::Bwrap(policy) => (
                "bwrap".to_string(),
                bwrap_argv(
                    &policy.read_only,
                    &policy.read_write,
                    inner,
                    policy.allow_network,
                ),
            ),
        }
    }
}

/// Read-write roots: cwd, session dir, `$TMPDIR` (canonicalized — on macOS
/// `/var/folders/...` resolves to `/private/var/folders/...`), and `/tmp`.
fn collect_read_write(cwd: &Path, session_dir: Option<&Path>) -> anyhow::Result<Vec<PathBuf>> {
    let mut paths: Vec<PathBuf> = Vec::new();
    let mut push = |path: PathBuf| {
        if !paths.contains(&path) {
            paths.push(path);
        }
    };
    push(cwd.canonicalize().with_context(|| {
        format!(
            "failed to canonicalize working directory `{}`",
            cwd.display()
        )
    })?);
    if let Some(dir) = session_dir {
        push(
            dir.canonicalize().with_context(|| {
                format!("failed to canonicalize session dir `{}`", dir.display())
            })?,
        );
    }
    push(canonical_or_raw(std::env::temp_dir()));
    push(canonical_or_raw(PathBuf::from("/tmp")));
    Ok(paths)
}

fn canonical_or_raw(path: PathBuf) -> PathBuf {
    path.canonicalize().unwrap_or(path)
}

/// Probe PATH for `python3` (manual `which` semantics — no subprocess) and
/// collect the READ-ONLY roots the sandbox (seatbelt profile / bwrap binds)
/// must whitelist for that interpreter to actually start (design §8: python3
/// must run inside the sandbox). Up to two roots:
///
/// - the venv root, when the PATH entry is a venv (`<venv>/bin/python3` with
///   `<venv>/pyvenv.cfg`): CPython's site.py stats pyvenv.cfg (metadata is
///   globally allowed) and then OPENs it — outside the whitelist that is a
///   fatal EPERM at interpreter startup. Whitelisting the venv root also
///   keeps its site-packages importable.
/// - the base install prefix (`<prefix>/bin/python3.x` → `<prefix>`),
///   canonicalized through .venv-style symlinks: uv/Homebrew interpreters
///   load libpython via @rpath from the prefix.
///
/// Empty when no python3 is on PATH or it is a system python (already
/// covered by the system read paths on both platforms). Only `python3` is
/// probed — design §8 promises exactly that, nothing more. The probe itself
/// is platform-independent (PATH search + pyvenv.cfg + prefix guards), so
/// uv-style prefixes like `~/.local/share/uv/python/cpython-3.13-...` are
/// found the same way on Linux and macOS.
#[cfg(any(unix, test))]
fn python_read_roots() -> Vec<PathBuf> {
    let Some(path_var) = std::env::var_os("PATH") else {
        return Vec::new();
    };
    python_read_roots_from_path(&path_var)
}

/// PATH-value-taking core of [`python_read_roots`] (tests inject a
/// controlled PATH instead of mutating the process-global one).
#[cfg(any(unix, test))]
fn python_read_roots_from_path(path_var: &std::ffi::OsStr) -> Vec<PathBuf> {
    let mut roots: Vec<PathBuf> = Vec::new();
    let mut push = |path: PathBuf| {
        if !roots.contains(&path) {
            roots.push(path);
        }
    };
    let Some(candidate) = find_executable_on_path(path_var, "python3") else {
        return roots;
    };
    // Venv detection uses the UNRESOLVED candidate path: the whole point of
    // `.venv/bin/python3` is that it is a symlink, and pyvenv.cfg sits next
    // to its bin dir.
    if let Some(venv) = candidate.parent().and_then(Path::parent) {
        if venv.join("pyvenv.cfg").is_file() {
            if let Ok(venv) = venv.canonicalize() {
                push(venv);
            }
        }
    }
    if let Ok(canonical) = candidate.canonicalize() {
        if let Some(prefix) = python_prefix_from_canonical(&canonical) {
            push(prefix);
        }
    }
    roots
}

/// First executable named `name` on the given PATH value, UNRESOLVED (the
/// caller needs the symlink path for venv detection and canonicalizes
/// separately for the install prefix).
#[cfg(any(unix, test))]
fn find_executable_on_path(path_var: &std::ffi::OsStr, name: &str) -> Option<PathBuf> {
    std::env::split_paths(path_var)
        .map(|dir| dir.join(name))
        .find(|candidate| is_executable(candidate))
}

/// Install prefix of a canonicalized interpreter: the parent of its `bin`
/// directory. Defensive guards — the prefix must exist AND its path must
/// contain "python": otherwise a `/usr/bin/python3` would put `/usr` on the
/// whitelist (already readable via the system list, and far broader than
/// this probe is meant to grant).
#[cfg(any(unix, test))]
fn python_prefix_from_canonical(canonical: &Path) -> Option<PathBuf> {
    let prefix = canonical.parent()?.parent()?;
    if !prefix.is_dir() {
        return None;
    }
    if !prefix.to_string_lossy().contains("python") {
        return None;
    }
    Some(prefix.to_path_buf())
}

#[cfg(any(unix, test))]
fn is_executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    // fs::metadata follows symlinks, so a .venv/bin/python3 symlink is
    // judged by the mode of the real interpreter.
    std::fs::metadata(path)
        .map(|meta| meta.is_file() && meta.permissions().mode() & 0o111 != 0)
        .unwrap_or(false)
}

/// Canonical target of `path` (meant for /etc/resolv.conf) when it leaves
/// `etc`: systemd-resolved hosts symlink /etc/resolv.conf into
/// /run/systemd/resolve/..., which the selective bind list does not cover —
/// without the extra bind, sandboxed DNS is dead. `etc` is a parameter so
/// tests can point at a fixture tree. None when the file is missing or
/// resolves inside `etc` (already covered by the /etc ro-bind).
#[cfg(any(target_os = "linux", test))]
fn resolv_conf_target_outside(path: &Path, etc: &Path) -> Option<PathBuf> {
    let target = path.canonicalize().ok()?;
    if target.starts_with(etc) {
        return None;
    }
    Some(target)
}

/// Production entry point: probe the real /etc/resolv.conf.
#[cfg(any(target_os = "linux", test))]
fn resolv_conf_read_root() -> Option<PathBuf> {
    resolv_conf_target_outside(Path::new("/etc/resolv.conf"), Path::new("/etc"))
}

/// Append the resolv.conf escape bind (`--ro-bind-try` covers a target that
/// vanished between this probe and exec) when the probe found one.
#[cfg(any(target_os = "linux", test))]
fn push_resolv_conf_bind(argv: &mut Vec<String>) {
    if let Some(target) = resolv_conf_read_root() {
        let display = target.display().to_string();
        argv.extend(["--ro-bind-try".into(), display.clone(), display]);
    }
}

/// `bwrap` argv shared by the bash tool and `sandbox wrap`: selective
/// read-only binds instead of a blanket `/` bind, a private pid namespace
/// with its own /proc, and an isolated network namespace unless the caller
/// opted in. `/tmp` becomes an empty tmpfs (scratch writes stay off the
/// host); read-write binds come after it because later mounts win.
///
/// #922 R-1: the mounted /proc must belong to the sandbox's own pid
/// namespace — never mount /proc without `--unshare-pid`.
#[cfg(any(target_os = "linux", test))]
fn bwrap_argv(
    read_only: &[PathBuf],
    read_write: &[PathBuf],
    inner: &[String],
    allow_network: bool,
) -> Vec<String> {
    let mut argv: Vec<String> = vec!["--die-with-parent".into(), "--unshare-pid".into()];
    if !allow_network {
        argv.push("--unshare-net".into());
    }
    // Read-only system roots a binary needs to start; missing ones are
    // skipped (e.g. /lib64 on some distros).
    for system_root in ["/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/opt"] {
        if Path::new(system_root).is_dir() {
            argv.extend(["--ro-bind".into(), system_root.into(), system_root.into()]);
        }
    }
    if read_write.iter().any(|path| path == Path::new("/tmp")) {
        argv.extend(["--tmpfs".into(), "/tmp".into()]);
    }
    for path in read_only {
        let display = path.display().to_string();
        argv.extend(["--ro-bind".into(), display.clone(), display]);
    }
    push_resolv_conf_bind(&mut argv);
    argv.extend(["--dev".into(), "/dev".into()]);
    // Private /proc: only meaningful (and safe to expose) inside the new pid
    // namespace created by --unshare-pid.
    argv.extend(["--proc".into(), "/proc".into()]);
    for path in read_write {
        if path == Path::new("/tmp") {
            continue;
        }
        let display = path.display().to_string();
        argv.extend(["--bind".into(), display.clone(), display]);
    }
    argv.push("--".into());
    argv.extend(inner.iter().cloned());
    argv
}

/// #715: probe the bash tool's exact policy once at startup (`true` inside
/// the namespaces). An environment that cannot create them — e.g. a
/// container whose bwrap cannot configure the private loopback (#39) —
/// fails closed HERE with an actionable error instead of failing every bash
/// call mid-run; it never falls back to the shared network namespace.
#[cfg(target_os = "linux")]
fn probe_bwrap_policy(policy: &BwrapPolicy) -> anyhow::Result<()> {
    let argv = bwrap_argv(
        &policy.read_only,
        &policy.read_write,
        &["true".to_string()],
        policy.allow_network,
    );
    let output = std::process::Command::new("bwrap")
        .args(argv)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::piped())
        .output()
        .context("bwrap not found")?;
    if output.status.success() {
        return Ok(());
    }
    let namespaces = if policy.allow_network {
        "pid"
    } else {
        "pid + network"
    };
    Err(anyhow!(
        "bwrap cannot create the bash tool's private {namespaces} namespaces ({}): {}; \
         fix the host (user namespaces; in containers also the capability to configure \
         the private loopback) or opt the node into network with --allow-network",
        output.status,
        String::from_utf8_lossy(&output.stderr).trim()
    ))
}

#[cfg(target_os = "linux")]
fn probe_linux() -> anyhow::Result<()> {
    let status = std::process::Command::new("bwrap")
        .arg("--version")
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .context("bwrap not found")?;
    if status.success() {
        Ok(())
    } else {
        Err(anyhow!("bwrap probe failed: {status}"))
    }
}

#[cfg(test)]
mod tests;
