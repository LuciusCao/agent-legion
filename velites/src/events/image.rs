//! Process-private image payload and constructors for [`ContentBlock`]. Public
//! serde/schema projection stays in the parent event definitions.

use super::ContentBlock;

/// Process-private encoded image bytes. Cloning a message clones the `Arc`, not
/// the image allocation. The custom `Debug` implementation deliberately keeps
/// payload bytes out of panic diagnostics just as serde keeps them off the wire.
#[doc(hidden)]
#[derive(Clone, PartialEq, Eq)]
pub struct ImageBytes(pub(crate) std::sync::Arc<[u8]>);

impl std::fmt::Debug for ImageBytes {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("ImageBytes")
            .field("len", &self.0.len())
            .finish_non_exhaustive()
    }
}

impl ContentBlock {
    /// Build an image block from locally validated bytes. The hash and byte
    /// count are derived here so public metadata cannot disagree with the
    /// provider-private payload at construction time.
    pub fn image(media_type: String, path: String, bytes: Vec<u8>) -> Self {
        use sha2::Digest;
        let byte_size = bytes.len() as u64;
        let sha256 = format!("{:x}", sha2::Sha256::digest(&bytes));
        Self::Image {
            media_type,
            byte_size,
            sha256,
            path,
            bytes: Some(ImageBytes(std::sync::Arc::from(bytes))),
        }
    }

    pub(crate) fn image_bytes(&self) -> Option<&[u8]> {
        match self {
            Self::Image {
                bytes: Some(bytes), ..
            } => Some(&bytes.0),
            _ => None,
        }
    }

    pub(crate) fn is_image(&self) -> bool {
        matches!(self, Self::Image { .. })
    }
}
