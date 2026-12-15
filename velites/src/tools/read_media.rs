//! `read_media`: one local PNG/JPEG image as a real multimodal tool result.
//!
//! Filesystem confinement is shared with `read`. Unlike `read`, only regular
//! files are accepted: directories and FIFOs are rejected before any blocking
//! read. Magic detection, dimension checks and a fully bounded decode all have
//! to succeed before bytes enter the provider-private conversation history.

use std::io::Read;
use std::path::{Component, Path, PathBuf};

use serde_json::Value;

use super::{resolve_readable, ToolContext, ToolError, ToolOutput};
use crate::events::ContentBlock;

pub const MAX_IMAGE_BYTES: u64 = 5 * 1024 * 1024;
pub const MAX_IMAGE_BASE64_BYTES: u64 = encoded_len(MAX_IMAGE_BYTES);
pub const MAX_IMAGE_WIDTH: u32 = 8_192;
pub const MAX_IMAGE_HEIGHT: u32 = 8_192;
pub const MAX_IMAGE_PIXELS: u64 = 16 * 1024 * 1024;
pub const MAX_DECODER_ALLOC_BYTES: u64 = 128 * 1024 * 1024;
pub const MAX_RUN_IMAGE_BYTES: u64 = 20 * 1024 * 1024;
pub const MAX_RUN_IMAGE_BASE64_BYTES: u64 =
    MAX_IMAGE_BASE64_BYTES * (MAX_RUN_IMAGE_BYTES / MAX_IMAGE_BYTES);
const MAX_PATH_BYTES: usize = 1024;

pub(crate) const fn encoded_len(raw_len: u64) -> u64 {
    raw_len.saturating_add(2) / 3 * 4
}

#[derive(Debug, Default)]
pub struct MediaRunBudget {
    raw_bytes: u64,
    base64_bytes: u64,
}

impl MediaRunBudget {
    /// Atomically account for all images in one successful tool result. A
    /// rejected result never becomes part of the model-facing history.
    pub fn record(&mut self, content: &[ContentBlock]) -> Result<(), String> {
        let mut raw_bytes = self.raw_bytes;
        let mut base64_bytes = self.base64_bytes;
        for block in content.iter().filter(|block| block.is_image()) {
            let ContentBlock::Image { byte_size, .. } = block else {
                unreachable!("filtered image blocks")
            };
            let bytes = block.image_bytes().ok_or_else(|| {
                String::from(
                    "read_media internal error: image bytes are missing before history append",
                )
            })?;
            if *byte_size != bytes.len() as u64 {
                return Err(
                    "read_media internal error: image metadata disagrees with its bytes".into(),
                );
            }
            raw_bytes = raw_bytes.checked_add(*byte_size).ok_or_else(|| {
                "read_media run cumulative original-byte budget overflowed".to_string()
            })?;
            base64_bytes = base64_bytes
                .checked_add(encoded_len(*byte_size))
                .ok_or_else(|| {
                    "read_media run cumulative Base64-byte budget overflowed".to_string()
                })?;
            if raw_bytes > MAX_RUN_IMAGE_BYTES {
                return Err(format!(
                    "read_media run cumulative original-byte budget exceeded: {raw_bytes} > {MAX_RUN_IMAGE_BYTES} bytes; start a smaller run or inspect fewer images"
                ));
            }
            if base64_bytes > MAX_RUN_IMAGE_BASE64_BYTES {
                return Err(format!(
                    "read_media run cumulative Base64-byte budget exceeded: {base64_bytes} > {MAX_RUN_IMAGE_BASE64_BYTES} bytes; start a smaller run or inspect fewer images"
                ));
            }
        }
        self.raw_bytes = raw_bytes;
        self.base64_bytes = base64_bytes;
        Ok(())
    }
}

pub async fn run(args: &Value, ctx: &ToolContext) -> ToolOutput {
    match run_inner(args, ctx) {
        Ok(output) => output,
        Err(err @ ToolError::InvalidArgs(_)) => ToolOutput::error(err.to_string()),
        Err(err) => ToolOutput::error(err.to_string()).measured(),
    }
}

fn run_inner(args: &Value, ctx: &ToolContext) -> Result<ToolOutput, ToolError> {
    let raw_path = args
        .get("path")
        .and_then(Value::as_str)
        .ok_or_else(|| ToolError::InvalidArgs("missing string field `path`".into()))?;
    if raw_path.is_empty() || raw_path.len() > MAX_PATH_BYTES {
        return Err(ToolError::InvalidArgs(format!(
            "`path` must contain 1..={MAX_PATH_BYTES} bytes"
        )));
    }
    if raw_path.chars().any(char::is_control) {
        return Err(ToolError::InvalidArgs(
            "`path` must not contain control characters".into(),
        ));
    }
    if raw_path.contains("://") || raw_path.starts_with("data:") {
        return Err(ToolError::InvalidArgs(
            "read_media accepts one local filesystem path only; URLs and data URIs are not supported".into(),
        ));
    }

    let resolved = resolve_readable(&ctx.cwd, &ctx.read_roots, raw_path)?;
    let display_path = safe_relative_path(&ctx.cwd, &ctx.read_roots, &resolved)?;
    let (file, size) = open_regular_file(&resolved)?;
    if size > MAX_IMAGE_BYTES {
        return Err(ToolError::TooLarge(format!(
            "{display_path} is {size} bytes, over the read_media single-image limit of {MAX_IMAGE_BYTES} bytes; no automatic resizing is performed"
        )));
    }
    let mut bytes = Vec::with_capacity(usize::try_from(size).unwrap_or(0));
    file.take(MAX_IMAGE_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(ToolError::Io)?;
    if bytes.len() as u64 > MAX_IMAGE_BYTES {
        return Err(ToolError::TooLarge(format!(
            "{display_path} exceeded the read_media single-image limit of {MAX_IMAGE_BYTES} bytes while being read"
        )));
    }
    if encoded_len(bytes.len() as u64) > MAX_IMAGE_BASE64_BYTES {
        return Err(ToolError::TooLarge(format!(
            "{display_path} exceeds the read_media Base64 limit of {MAX_IMAGE_BASE64_BYTES} bytes"
        )));
    }

    let format = image::guess_format(&bytes).map_err(|_| {
        ToolError::InvalidMedia(format!(
            "{display_path} is not a supported image; read_media accepts PNG or JPEG only"
        ))
    })?;
    let media_type = match format {
        image::ImageFormat::Png => "image/png",
        image::ImageFormat::Jpeg => "image/jpeg",
        _ => {
            return Err(ToolError::InvalidMedia(format!(
                "{display_path} has unsupported magic bytes; read_media accepts PNG or JPEG only (not GIF/WebP/URL inputs)"
            )))
        }
    };
    let (width, height) = image::ImageReader::with_format(std::io::Cursor::new(&bytes), format)
        .into_dimensions()
        .map_err(|err| {
            ToolError::InvalidMedia(format!("failed to read image dimensions: {err}"))
        })?;
    validate_dimensions(width, height)?;

    let mut reader = image::ImageReader::with_format(std::io::Cursor::new(&bytes), format);
    reader.limits(decoder_limits());
    let decoded = reader.decode().map_err(|err| {
        ToolError::InvalidMedia(format!(
            "{display_path} failed PNG/JPEG decoding within the configured limits: {err}"
        ))
    })?;
    if decoded.width() != width || decoded.height() != height {
        return Err(ToolError::InvalidMedia(format!(
            "{display_path} dimensions changed during decoding; refusing inconsistent image"
        )));
    }

    let text = format!(
        "Read {display_path} as {media_type}; {width}x{height} pixels; {} original bytes. One image is attached for visual inspection.",
        bytes.len()
    );
    let output_bytes = bytes.len() as u64;
    Ok(ToolOutput {
        content: vec![
            ContentBlock::Text { text },
            ContentBlock::image(media_type.into(), display_path, bytes),
        ],
        is_error: false,
        output_bytes,
        timing: None,
    })
}

fn validate_dimensions(width: u32, height: u32) -> Result<(), ToolError> {
    if width == 0 || height == 0 {
        return Err(ToolError::InvalidMedia(
            "image width and height must both be positive".into(),
        ));
    }
    if width > MAX_IMAGE_WIDTH || height > MAX_IMAGE_HEIGHT {
        return Err(ToolError::TooLarge(format!(
            "image dimensions {width}x{height} exceed the {MAX_IMAGE_WIDTH}x{MAX_IMAGE_HEIGHT} width/height limits; no automatic resizing is performed"
        )));
    }
    let pixels = u64::from(width) * u64::from(height);
    if pixels > MAX_IMAGE_PIXELS {
        return Err(ToolError::TooLarge(format!(
            "image has {pixels} pixels, over the {MAX_IMAGE_PIXELS}-pixel decode budget; no automatic resizing is performed"
        )));
    }
    Ok(())
}

fn decoder_limits() -> image::Limits {
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(MAX_IMAGE_WIDTH);
    limits.max_image_height = Some(MAX_IMAGE_HEIGHT);
    limits.max_alloc = Some(MAX_DECODER_ALLOC_BYTES);
    limits
}

fn open_regular_file(path: &Path) -> Result<(std::fs::File, u64), ToolError> {
    let metadata = std::fs::symlink_metadata(path)?;
    if !metadata.file_type().is_file() {
        return Err(ToolError::InvalidMedia(
            "read_media requires a regular file; directories, FIFOs, devices and sockets are not supported".into(),
        ));
    }
    let mut options = std::fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.open(path)?;
    let metadata = file.metadata()?;
    if !metadata.is_file() {
        return Err(ToolError::InvalidMedia(
            "read_media target changed to a non-regular file while opening".into(),
        ));
    }
    Ok((file, metadata.len()))
}

fn safe_relative_path(
    cwd: &Path,
    read_roots: &[PathBuf],
    resolved: &Path,
) -> Result<String, ToolError> {
    let relative = if let Ok(relative) = resolved.strip_prefix(cwd) {
        relative
    } else {
        read_roots
            .iter()
            .find_map(|root| {
                if resolved == root.as_path() && root.is_file() {
                    root.file_name().map(Path::new)
                } else {
                    resolved.strip_prefix(root).ok()
                }
            })
            .ok_or_else(|| ToolError::SandboxEscape(resolved.display().to_string()))?
    };
    if relative.as_os_str().is_empty()
        || !relative
            .components()
            .all(|component| matches!(component, Component::Normal(_)))
    {
        return Err(ToolError::InvalidMedia(
            "read_media could not derive a safe relative path for external metadata".into(),
        ));
    }
    let display = relative.to_string_lossy().replace('\\', "/");
    if display.is_empty()
        || !Path::new(&display)
            .components()
            .all(|component| matches!(component, Component::Normal(_)))
    {
        return Err(ToolError::InvalidMedia(
            "read_media could not derive a safe relative path for external metadata".into(),
        ));
    }
    if display.len() > MAX_PATH_BYTES {
        return Err(ToolError::InvalidMedia(
            "read_media relative path exceeds the external metadata limit".into(),
        ));
    }
    Ok(display)
}
