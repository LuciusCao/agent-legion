use std::io::Cursor;
use std::path::Path;

use velites::events::ContentBlock;
use velites::tools::read_media::{
    MediaRunBudget, MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, MAX_IMAGE_WIDTH,
};
use velites::tools::{ToolContext, ToolKind, ToolOutput};

fn ctx(cwd: &Path) -> ToolContext {
    ToolContext {
        cwd: cwd.canonicalize().unwrap(),
        cancel: velites::cancel::CancelToken::default(),
        sandbox: None,
        read_roots: Vec::new(),
        skill_dirs: Vec::new(),
    }
}

fn encoded_image(format: image::ImageFormat) -> Vec<u8> {
    let image = image::RgbImage::from_fn(3, 2, |x, y| {
        if (x + y) % 2 == 0 {
            image::Rgb([220, 30, 40])
        } else {
            image::Rgb([20, 60, 210])
        }
    });
    let mut encoded = Cursor::new(Vec::new());
    image::DynamicImage::ImageRgb8(image)
        .write_to(&mut encoded, format)
        .unwrap();
    encoded.into_inner()
}

fn text(output: &ToolOutput) -> &str {
    output
        .content
        .iter()
        .find_map(|block| match block {
            ContentBlock::Text { text } => Some(text.as_str()),
            _ => None,
        })
        .unwrap_or("")
}

fn assert_rejected_without_image(output: &ToolOutput) {
    assert!(output.is_error, "expected rejection, got {}", text(output));
    assert!(!output
        .content
        .iter()
        .any(|block| matches!(block, ContentBlock::Image { .. })));
}

#[tokio::test]
async fn png_and_jpeg_decode_into_real_image_blocks_with_public_metadata_only() {
    for (format, name, media_type) in [
        (
            image::ImageFormat::Png,
            "contact.any-extension",
            "image/png",
        ),
        (image::ImageFormat::Jpeg, "contact.jpg", "image/jpeg"),
    ] {
        let dir = tempfile::tempdir().unwrap();
        let bytes = encoded_image(format);
        std::fs::write(dir.path().join(name), &bytes).unwrap();
        let output = ToolKind::ReadMedia
            .execute(&serde_json::json!({"path": name}), &ctx(dir.path()))
            .await;
        assert!(!output.is_error, "{}", text(&output));
        assert_eq!(output.output_bytes, bytes.len() as u64);
        assert_eq!(output.content.len(), 2);
        let image = output
            .content
            .iter()
            .find(|block| matches!(block, ContentBlock::Image { .. }))
            .expect("real image block");
        match image {
            ContentBlock::Image {
                media_type: actual,
                byte_size,
                sha256,
                path,
                ..
            } => {
                assert_eq!(actual, media_type);
                assert_eq!(*byte_size, bytes.len() as u64);
                assert_eq!(sha256.len(), 64);
                assert_eq!(path, name);
            }
            _ => unreachable!(),
        }
        let public = serde_json::to_string(&output.content).unwrap();
        assert!(public.contains("\"type\":\"image\""));
        assert!(public.contains("\"mediaType\""));
        assert!(!public.contains("base64"));
        assert!(!public.contains("data:image"));
        assert!(!public.contains("\"bytes\""));
    }
}

#[tokio::test]
async fn read_root_image_projects_root_relative_path_not_absolute_or_parent_segments() {
    let dir = tempfile::tempdir().unwrap();
    let cwd = dir.path().join("job");
    let skill = dir.path().join("skill");
    std::fs::create_dir(&cwd).unwrap();
    std::fs::create_dir(&skill).unwrap();
    std::fs::write(
        skill.join("contact.png"),
        encoded_image(image::ImageFormat::Png),
    )
    .unwrap();
    let mut context = ctx(&cwd);
    context.read_roots = vec![skill.canonicalize().unwrap()];

    let output = ToolKind::ReadMedia
        .execute(
            &serde_json::json!({"path": skill.join("contact.png").to_string_lossy()}),
            &context,
        )
        .await;
    assert!(!output.is_error, "{}", text(&output));
    let public = serde_json::to_value(&output.content).unwrap();
    assert_eq!(public[1]["path"], "contact.png");
    assert!(!public[1]["path"].as_str().unwrap().contains(".."));
    assert!(!public[1]["path"].as_str().unwrap().starts_with('/'));
}

#[tokio::test]
async fn exact_file_read_root_uses_file_name_without_admitting_siblings() {
    let dir = tempfile::tempdir().unwrap();
    let cwd = dir.path().join("job");
    let cache = dir.path().join("materials_cache");
    std::fs::create_dir(&cwd).unwrap();
    std::fs::create_dir(&cache).unwrap();
    let material = cache.join("contact.png");
    let sibling = cache.join("sibling.png");
    let bytes = encoded_image(image::ImageFormat::Png);
    std::fs::write(&material, &bytes).unwrap();
    std::fs::write(&sibling, encoded_image(image::ImageFormat::Png)).unwrap();
    let mut context = ctx(&cwd);
    context.read_roots = vec![material.canonicalize().unwrap()];

    let output = ToolKind::ReadMedia
        .execute(
            &serde_json::json!({"path": material.to_string_lossy()}),
            &context,
        )
        .await;
    assert!(!output.is_error, "{}", text(&output));
    assert_eq!(output.output_bytes, bytes.len() as u64);
    assert_eq!(
        output.content[1],
        ContentBlock::image("image/png".into(), "contact.png".into(), bytes.clone())
    );
    let public = serde_json::to_string(&output.content).unwrap();
    assert!(!public.contains(material.to_string_lossy().as_ref()));
    assert!(!public.contains(cache.to_string_lossy().as_ref()));

    let output = ToolKind::ReadMedia
        .execute(
            &serde_json::json!({"path": sibling.to_string_lossy()}),
            &context,
        )
        .await;
    assert!(output.is_error);
    assert!(text(&output).contains("sandbox"), "{}", text(&output));

    #[cfg(unix)]
    {
        let outside = dir.path().join("outside.png");
        std::fs::write(&outside, encoded_image(image::ImageFormat::Png)).unwrap();
        for (name, target) in [
            ("sibling-link.png", &sibling),
            ("outside-link.png", &outside),
        ] {
            std::os::unix::fs::symlink(target, cwd.join(name)).unwrap();
            let output = ToolKind::ReadMedia
                .execute(&serde_json::json!({"path": name}), &context)
                .await;
            assert_rejected_without_image(&output);
            assert!(text(&output).contains("sandbox"), "{}", text(&output));
        }
    }
}

#[cfg(unix)]
#[tokio::test]
async fn backslash_file_names_cannot_escape_public_metadata_after_normalization() {
    let dir = tempfile::tempdir().unwrap();
    let cwd = dir.path().join("job");
    let directory_root = dir.path().join("skill");
    let cache = dir.path().join("materials_cache");
    std::fs::create_dir(&cwd).unwrap();
    std::fs::create_dir(&directory_root).unwrap();
    std::fs::create_dir(&cache).unwrap();

    for name in [r"..\outside.png", r"\absolute.png"] {
        let cwd_image = cwd.join(name);
        let directory_image = directory_root.join(name);
        let exact_image = cache.join(name);
        for path in [&cwd_image, &directory_image, &exact_image] {
            std::fs::write(path, encoded_image(image::ImageFormat::Png)).unwrap();
        }
        let cases = [
            (Vec::new(), cwd_image),
            (
                vec![directory_root.canonicalize().unwrap()],
                directory_image,
            ),
            (vec![exact_image.canonicalize().unwrap()], exact_image),
        ];
        for (read_roots, path) in cases {
            let mut context = ctx(&cwd);
            context.read_roots = read_roots;
            let output = ToolKind::ReadMedia
                .execute(
                    &serde_json::json!({"path": path.to_string_lossy()}),
                    &context,
                )
                .await;
            assert_rejected_without_image(&output);
            assert!(
                text(&output).contains("safe relative path"),
                "{name}: {}",
                text(&output)
            );
        }
    }
}

#[tokio::test]
async fn cwd_and_directory_roots_still_reject_empty_relative_paths() {
    let dir = tempfile::tempdir().unwrap();
    let cwd = dir.path().join("job");
    let directory_root = dir.path().join("skill");
    std::fs::create_dir(&cwd).unwrap();
    std::fs::create_dir(&directory_root).unwrap();
    let cwd_context = ctx(&cwd);
    let mut directory_context = ctx(&cwd);
    directory_context.read_roots = vec![directory_root.canonicalize().unwrap()];

    for (context, target) in [(&cwd_context, &cwd), (&directory_context, &directory_root)] {
        let output = ToolKind::ReadMedia
            .execute(
                &serde_json::json!({"path": target.to_string_lossy()}),
                context,
            )
            .await;
        assert_rejected_without_image(&output);
        assert!(
            text(&output).contains("safe relative path"),
            "{}",
            text(&output)
        );
    }
}

#[tokio::test]
async fn rejects_url_batch_and_unsupported_magic() {
    let dir = tempfile::tempdir().unwrap();
    for args in [
        serde_json::json!({"path": "https://example.test/contact.png"}),
        serde_json::json!({"path": ["one.png", "two.png"]}),
        serde_json::json!({"path": "data:image/png;base64,AAAA"}),
    ] {
        let output = ToolKind::ReadMedia.execute(&args, &ctx(dir.path())).await;
        assert!(output.is_error);
        assert!(text(&output).contains("invalid tool arguments"));
    }

    std::fs::write(dir.path().join("animation.png"), b"GIF89a-not-a-png").unwrap();
    let output = ToolKind::ReadMedia
        .execute(
            &serde_json::json!({"path": "animation.png"}),
            &ctx(dir.path()),
        )
        .await;
    assert!(output.is_error);
    assert!(text(&output).contains("PNG or JPEG only"));
    assert!(text(&output).contains("GIF/WebP"));
}

#[tokio::test]
async fn corrupt_image_with_png_magic_fails_real_decode() {
    let dir = tempfile::tempdir().unwrap();
    let mut bytes = b"\x89PNG\r\n\x1a\n".to_vec();
    bytes.extend_from_slice(b"definitely-not-a-valid-png");
    std::fs::write(dir.path().join("broken.jpg"), bytes).unwrap();
    let output = ToolKind::ReadMedia
        .execute(&serde_json::json!({"path": "broken.jpg"}), &ctx(dir.path()))
        .await;
    assert!(output.is_error);
    assert!(text(&output).contains("invalid media"), "{}", text(&output));
}

#[tokio::test]
async fn original_byte_limit_is_enforced_before_decoding() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::write(
        dir.path().join("huge.png"),
        vec![b'x'; MAX_IMAGE_BYTES as usize + 1],
    )
    .unwrap();
    let output = ToolKind::ReadMedia
        .execute(&serde_json::json!({"path": "huge.png"}), &ctx(dir.path()))
        .await;
    assert!(output.is_error);
    assert!(text(&output).contains("single-image limit"));
    assert!(text(&output).contains("no automatic resizing"));
}

fn crc32(bytes: &[u8]) -> u32 {
    let mut crc = !0u32;
    for byte in bytes {
        crc ^= u32::from(*byte);
        for _ in 0..8 {
            crc = (crc >> 1) ^ (0xedb8_8320 & (0u32.wrapping_sub(crc & 1)));
        }
    }
    !crc
}

fn png_header_with_dimensions(width: u32, height: u32) -> Vec<u8> {
    let mut bytes = encoded_image(image::ImageFormat::Png);
    bytes[16..20].copy_from_slice(&width.to_be_bytes());
    bytes[20..24].copy_from_slice(&height.to_be_bytes());
    let checksum = crc32(&bytes[12..29]);
    bytes[29..33].copy_from_slice(&checksum.to_be_bytes());
    bytes
}

#[tokio::test]
async fn dimension_and_pixel_bombs_fail_before_full_decode() {
    for (width, height, expected) in [
        (MAX_IMAGE_WIDTH + 1, 1, "width/height limits"),
        (5_000, 5_000, "pixel decode budget"),
    ] {
        assert!(u64::from(width) * u64::from(height) > MAX_IMAGE_PIXELS || width > MAX_IMAGE_WIDTH);
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(
            dir.path().join("bomb.png"),
            png_header_with_dimensions(width, height),
        )
        .unwrap();
        let output = ToolKind::ReadMedia
            .execute(&serde_json::json!({"path": "bomb.png"}), &ctx(dir.path()))
            .await;
        assert!(output.is_error);
        assert!(text(&output).contains(expected), "{}", text(&output));
    }
}

#[tokio::test]
async fn path_escape_and_symlink_escape_are_rejected() {
    let dir = tempfile::tempdir().unwrap();
    let cwd = dir.path().join("job");
    std::fs::create_dir(&cwd).unwrap();
    std::fs::write(
        dir.path().join("outside.png"),
        encoded_image(image::ImageFormat::Png),
    )
    .unwrap();

    let output = ToolKind::ReadMedia
        .execute(&serde_json::json!({"path": "../outside.png"}), &ctx(&cwd))
        .await;
    assert!(output.is_error);
    assert!(text(&output).contains("sandbox"));

    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(dir.path().join("outside.png"), cwd.join("link.png")).unwrap();
        let output = ToolKind::ReadMedia
            .execute(&serde_json::json!({"path": "link.png"}), &ctx(&cwd))
            .await;
        assert!(output.is_error);
        assert!(text(&output).contains("sandbox"));
    }
}

#[tokio::test]
async fn directories_and_fifos_are_rejected_without_opening_a_reader() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir(dir.path().join("directory.png")).unwrap();
    let output = ToolKind::ReadMedia
        .execute(
            &serde_json::json!({"path": "directory.png"}),
            &ctx(dir.path()),
        )
        .await;
    assert!(output.is_error);
    assert!(text(&output).contains("regular file"));

    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        let fifo = dir.path().join("pipe.png");
        let path = std::ffi::CString::new(fifo.as_os_str().as_bytes()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(path.as_ptr(), 0o600) }, 0);
        let output = ToolKind::ReadMedia
            .execute(&serde_json::json!({"path": "pipe.png"}), &ctx(dir.path()))
            .await;
        assert!(output.is_error);
        assert!(text(&output).contains("FIFOs"));
    }
}

#[test]
fn run_budget_is_cumulative_and_atomic_on_rejection() {
    let mut budget = MediaRunBudget::default();
    for _ in 0..4 {
        let block = ContentBlock::image(
            "image/png".into(),
            "contact.png".into(),
            vec![0; MAX_IMAGE_BYTES as usize],
        );
        budget.record(&[block]).unwrap();
    }
    let rejected = ContentBlock::image("image/png".into(), "tiny.png".into(), vec![0]);
    let error = budget.record(std::slice::from_ref(&rejected)).unwrap_err();
    assert!(error.contains("run cumulative original-byte budget"));
    // Rejection did not partially account the fifth image: a zero-image tool
    // result remains valid and the same one-image request is rejected again.
    budget.record(&[]).unwrap();
    assert!(budget.record(&[rejected]).is_err());
}
