//! One explicitly declared, read-only material file for an Agent run.

use std::io::Read;
use std::path::{Path, PathBuf};

use anyhow::{anyhow, Context};
use sha2::{Digest, Sha256};

use crate::cli::Cli;

pub struct MaterialInput {
    pub path: PathBuf,
}

/// A material below the system temp dir drops that broad scratch grant for
/// this run. Job/session overlap is rejected for every tool combination by
/// [`MaterialInput::from_cli`], independently of Bash sandbox construction.
pub fn read_only_root(path: &Path, read_write: &mut Vec<PathBuf>) -> anyhow::Result<PathBuf> {
    let canonical = path
        .canonicalize()
        .with_context(|| format!("failed to canonicalize material root `{}`", path.display()))?;
    for temporary in [std::env::temp_dir(), PathBuf::from("/tmp")] {
        let temporary = temporary.canonicalize().unwrap_or(temporary);
        if canonical.starts_with(&temporary) {
            read_write.retain(|root| root != &temporary);
        }
    }
    Ok(canonical)
}

fn reject_job_session_overlap(
    path: &Path,
    cwd: &Path,
    session_dir: Option<&Path>,
) -> anyhow::Result<()> {
    for root in [Some(cwd), session_dir].into_iter().flatten() {
        let root = root.canonicalize().with_context(|| {
            format!(
                "failed to canonicalize job/session root `{}`",
                root.display()
            )
        })?;
        if path.starts_with(&root) {
            return Err(anyhow!(
                "declared material `{}` is inside a read-write job/session root",
                path.display()
            ));
        }
    }
    Ok(())
}

impl MaterialInput {
    pub fn from_cli(cli: &Cli, cwd: &Path) -> anyhow::Result<Option<Self>> {
        let any = cli.material.is_some()
            || cli.material_id.is_some()
            || cli.material_sha256.is_some()
            || cli.material_size_bytes.is_some();
        if !any {
            return Ok(None);
        }
        if cli.no_sandbox {
            return Err(anyhow!(
                "--material cannot be combined with --no-sandbox: the read-only cache boundary must stay enforced"
            ));
        }
        let path = cli.material.as_deref().ok_or_else(|| {
            anyhow!("--material-id/--material-sha256/--material-size-bytes require --material")
        })?;
        let id = cli
            .material_id
            .as_deref()
            .filter(|value| !value.is_empty())
            .ok_or_else(|| anyhow!("--material requires a non-empty --material-id"))?;
        let expected_hash = cli
            .material_sha256
            .as_deref()
            .ok_or_else(|| anyhow!("--material requires --material-sha256"))?;
        let expected_size = cli
            .material_size_bytes
            .ok_or_else(|| anyhow!("--material requires --material-size-bytes"))?;
        let material = Self::load(path, id, expected_hash, expected_size)?;
        reject_job_session_overlap(&material.path, cwd, cli.session_dir.as_deref())?;
        Ok(Some(material))
    }

    pub fn load(
        path: &Path,
        id: &str,
        expected_hash: &str,
        expected_size: u64,
    ) -> anyhow::Result<Self> {
        if expected_hash.len() != 64
            || !expected_hash
                .as_bytes()
                .iter()
                .all(|byte| byte.is_ascii_hexdigit())
        {
            return Err(anyhow!("material {id} has an invalid declared SHA-256"));
        }
        let source = std::fs::symlink_metadata(path)
            .with_context(|| format!("failed to stat declared material {id}"))?;
        if source.file_type().is_symlink() || !source.is_file() {
            return Err(anyhow!(
                "declared material {id} is not a regular, non-symlink file"
            ));
        }
        let canonical = path
            .canonicalize()
            .with_context(|| format!("failed to canonicalize declared material {id}"))?;
        let mut file = std::fs::File::open(&canonical)
            .with_context(|| format!("failed to open declared material {id}"))?;
        let size = file
            .metadata()
            .with_context(|| format!("failed to stat declared material {id}"))?
            .len();
        if size != expected_size {
            return Err(anyhow!(
                "declared material {id} size {size} does not match expected size {expected_size}"
            ));
        }
        let mut hasher = Sha256::new();
        let mut buffer = [0_u8; 1024 * 1024];
        loop {
            let read = file
                .read(&mut buffer)
                .with_context(|| format!("failed to read declared material {id}"))?;
            if read == 0 {
                break;
            }
            hasher.update(&buffer[..read]);
        }
        let actual = format!("{:x}", hasher.finalize());
        if !actual.eq_ignore_ascii_case(expected_hash) {
            return Err(anyhow!(
                "declared material {id} SHA-256 {actual} does not match expected {expected_hash}"
            ));
        }
        Ok(Self { path: canonical })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn verifies_bytes_and_rejects_poison() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("material.bin");
        std::fs::write(&path, b"material-bytes").unwrap();
        let loaded = MaterialInput::load(&path, "m1", &sha256_hex(b"material-bytes"), 14).unwrap();
        assert_eq!(loaded.path, path.canonicalize().unwrap());
        assert!(MaterialInput::load(&path, "m1", &"0".repeat(64), 14).is_err());
        assert!(MaterialInput::load(&path, "m1", &sha256_hex(b"material-bytes"), 13).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn rejects_a_symlink_even_when_its_target_has_the_right_bytes() {
        let dir = tempfile::tempdir().unwrap();
        let target = dir.path().join("target");
        let link = dir.path().join("link");
        std::fs::write(&target, b"material-bytes").unwrap();
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert!(MaterialInput::load(&link, "m1", &sha256_hex(b"material-bytes"), 14).is_err());
    }

    fn sha256_hex(bytes: &[u8]) -> String {
        let mut hasher = Sha256::new();
        hasher.update(bytes);
        format!("{:x}", hasher.finalize())
    }
}
