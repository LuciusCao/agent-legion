//! Child-process lifecycle of the `bash` tool, split out of `bash.rs` for
//! the file-size budget:
//!
//! - exit observation without reaping, and process-group termination
//!   (TERM → grace → KILL, design §8);
//! - the post-exit cleanup (#942): once the command has exited (or was
//!   terminated), its process group gets TERM, a bounded drain and a final
//!   KILL, so a background process can neither hang the tool call nor
//!   outlive it;
//! - early tool-future Drop (#469): ChildGuard synchronously KILLs the saved
//!   process group, then retains its Child through a bounded deferred KILL
//!   before dropping it, without blocking the caller. Processes that escaped
//!   with setsid are outside that group and are not targeted;
//! - the bounded pipe reader (#637 capture cap, #469 first-byte offset).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use tokio::io::AsyncReadExt;
use tokio_util::sync::CancellationToken;

use super::elapsed_ms;

/// TERM → KILL grace on the timeout / cancel paths.
pub(super) const TERM_GRACE: Duration = Duration::from_secs(3);

/// #942: how long the pipe readers may keep draining after the command is
/// gone. Past it the process group is SIGKILLed (and readers still blocked
/// by a process outside the group stop with what they collected).
pub(super) const DRAIN_GRACE: Duration = Duration::from_secs(2);

/// One pipe reader task and its joined result.
pub(super) type Reader = tokio::task::JoinHandle<std::io::Result<PipeCapture>>;
pub(super) type ReaderResult = Result<std::io::Result<PipeCapture>, tokio::task::JoinError>;

/// After the final group KILL, how long the readers may take to see EOF
/// before they are stopped. Early Drop uses the same bounded settle window
/// before its deferred group KILL and Child drop.
const KILL_SETTLE: Duration = Duration::from_millis(500);

/// Signal the child's process group (spawned with process_group(0), so
/// pgid == pid). Callers only signal while the leader is still UNREAPED
/// (see [`wait_exited`]): its zombie keeps the group id reserved, so the
/// signal can only reach this command's own group.
fn signal_group(pid: Option<u32>, signal: libc::c_int) -> std::io::Result<()> {
    #[cfg(unix)]
    if let Some(pid) = pid {
        if unsafe { libc::killpg(pid as libc::pid_t, signal) } != 0 {
            return Err(std::io::Error::last_os_error());
        }
    }
    Ok(())
}

/// Running and ExitedUnreaped keep the owned Child's pgid reserved. Reaped
/// is our successful wait; IdentityLost (ECHILD) means that proof is gone.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ChildState {
    Running,
    ExitedUnreaped,
    Reaped,
    IdentityLost,
}

/// Owns the child until after the final group KILL and successful reap, or
/// until ECHILD proves that its group identity is lost. If the tool future
/// is dropped early, Drop signals the still-owned group synchronously, then
/// keeps the Child alive through a delayed second KILL without blocking the
/// caller. The deferred pass catches a descendant published by an in-flight
/// fork after the first group traversal; the unreaped leader reserves the
/// pgid until that last signal.
pub struct ChildGuard<C: Send + 'static = tokio::process::Child> {
    pub(super) child: Option<C>,
    pub(super) pid: Option<u32>,
    pub state: ChildState,
    pub signal: Arc<dyn Fn(Option<u32>, libc::c_int) -> std::io::Result<()> + Send + Sync>,
}

impl<C: Send + 'static> ChildGuard<C> {
    pub fn new(child: C, pid: Option<u32>) -> Self {
        Self {
            child: Some(child),
            pid,
            state: ChildState::Running,
            signal: Arc::new(signal_group),
        }
    }

    pub fn record_wait_result(
        &mut self,
        result: std::io::Result<std::process::ExitStatus>,
    ) -> std::io::Result<std::process::ExitStatus> {
        match &result {
            Ok(_) => self.state = ChildState::Reaped,
            Err(error) if error.raw_os_error() == Some(libc::ECHILD) => {
                self.state = ChildState::IdentityLost
            }
            Err(_) => {}
        }
        result
    }
}

impl ChildGuard<tokio::process::Child> {
    /// Reap or lost identity disarms; other errors retain group cleanup.
    pub async fn wait(&mut self) -> std::io::Result<std::process::ExitStatus> {
        let result = self.child.as_mut().expect("child is owned").wait().await;
        self.record_wait_result(result)
    }
}

impl<C: Send + 'static> Drop for ChildGuard<C> {
    fn drop(&mut self) {
        if matches!(self.state, ChildState::Running | ChildState::ExitedUnreaped) {
            let _ = (self.signal)(self.pid, libc::SIGKILL);
            let (pid, signal) = (self.pid, self.signal.clone());
            if let Ok(runtime) = tokio::runtime::Handle::try_current() {
                let child = self.child.take();
                runtime.spawn(async move {
                    tokio::time::sleep(KILL_SETTLE).await;
                    let _ = signal(pid, libc::SIGKILL);
                    drop(child);
                });
            }
        }
    }
}

/// Resolve once the child has exited, WITHOUT reaping it (`waitid` with
/// `WNOWAIT`; #942). The caller reaps with `Child::wait` only after the
/// last group signal.
#[cfg(unix)]
pub(super) fn wait_exited(pid: Option<u32>) -> tokio::task::JoinHandle<()> {
    tokio::task::spawn_blocking(move || {
        let Some(pid) = pid else { return };
        loop {
            // SAFETY: waitid only writes into the zeroed siginfo we own.
            let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
            let options = libc::WEXITED | libc::WNOWAIT;
            let rc = unsafe { libc::waitid(libc::P_PID, pid as libc::id_t, &mut info, options) };
            let interrupted = std::io::Error::last_os_error().raw_os_error() == Some(libc::EINTR);
            if rc == 0 || !interrupted {
                return;
            }
        }
    })
}

/// velites supports unix workers only; elsewhere exit is never observed
/// early and the timeout path ends the command.
#[cfg(not(unix))]
pub(super) fn wait_exited(_pid: Option<u32>) -> tokio::task::JoinHandle<()> {
    tokio::spawn(std::future::pending())
}

/// TERM → grace → KILL the child's process group until the leader has
/// exited (it stays unreaped for the drain that follows).
pub(super) async fn terminate(pid: Option<u32>, mut exited: tokio::task::JoinHandle<()>) {
    let _ = signal_group(pid, libc::SIGTERM);
    if tokio::time::timeout(TERM_GRACE, &mut exited).await.is_err() {
        let _ = signal_group(pid, libc::SIGKILL);
        let _ = exited.await;
    }
}

/// #942: called once the leader has exited (unreaped). SIGTERM the group,
/// give the readers [`DRAIN_GRACE`], then SIGKILL the group
/// UNCONDITIONALLY — leftovers that ignore TERM or closed the pipes must
/// not outlive the call — and, past [`KILL_SETTLE`], cancel `stop` so
/// readers still blocked by a process that left the group return what they
/// collected. A process outside the group is never signalled.
pub(super) async fn drain_after_exit(
    pid: Option<u32>,
    readers: [Reader; 2],
    stop: CancellationToken,
) -> [ReaderResult; 2] {
    let _ = signal_group(pid, libc::SIGTERM);
    let [stdout, stderr] = readers;
    let mut both = std::pin::pin!(async move { tokio::join!(stdout, stderr) });
    let drained = tokio::time::timeout(DRAIN_GRACE, &mut both).await;
    let _ = signal_group(pid, libc::SIGKILL);
    let (stdout, stderr) = match drained {
        Ok(results) => results,
        Err(_) => match tokio::time::timeout(KILL_SETTLE, &mut both).await {
            Ok(results) => results,
            Err(_) => {
                stop.cancel();
                both.await
            }
        },
    };
    [stdout, stderr]
}

/// 一条输出 pipe 的采集结果（#637 带上限读取）。
pub(super) struct PipeCapture {
    /// 流头部，至多 `max_bytes` 字节；触顶后的字节只计数、不保留。
    pub(super) head: Vec<u8>,
    /// 完整流字节数（保留的头部 + 丢弃的尾部）——`output_bytes` 的统计
    /// 口径，触顶前后一致。
    pub(super) total_bytes: u64,
    /// 是否触顶（`total_bytes > max_bytes`，即确有字节被丢弃）。
    pub(super) hit_cap: bool,
    /// 首个非空 PRE-BOUNDARY 读的毫秒偏移（#469），语义与上限无关。
    pub(super) first_byte_ms: Option<u64>,
}

/// Read one output pipe to EOF, keeping at most `max_bytes` HEAD bytes in
/// memory (#637) and recording the elapsed offset of the first non-empty
/// PRE-BOUNDARY read (#469). `None` when the stream never produced a byte
/// before the `boundary` flag fired (bytes after it are still collected
/// into the head — output semantics are unchanged — but they cannot claim
/// firstByteMs).
///
/// #637: past the cap the bytes are counted into `total_bytes` but dropped —
/// the loop NEVER stops reading on its own, because a pipe that is not
/// drained to EOF backpressure-blocks the child's write side (a `cat
/// hugefile` would hang instead of finishing). The only early stop is the
/// `stop` token (#942 drain bound, see [`drain_after_exit`]): the reader
/// then returns what it collected so far. Error semantics are unchanged:
/// the first error aborts the read and propagates.
pub(super) async fn read_with_first_byte<R: tokio::io::AsyncRead + Unpin>(
    pipe: &mut R,
    started: Instant,
    boundary: Arc<AtomicBool>,
    max_bytes: usize,
    stop: CancellationToken,
) -> std::io::Result<PipeCapture> {
    let mut head = Vec::new();
    let mut total_bytes: u64 = 0;
    let mut first_byte_ms = None;
    let mut chunk = [0u8; 8192];
    loop {
        // Pipe reads are cancel-safe: a read dropped by the stop branch
        // consumed no bytes.
        let n = tokio::select! {
            read = pipe.read(&mut chunk) => read?,
            _ = stop.cancelled() => break,
        };
        if n == 0 {
            break;
        }
        // A byte that lands after the exit/timeout boundary fired is
        // output-only (the child is already gone; e.g. a TERM handler's
        // parting print) — it must not retroactively own the prelude.
        if first_byte_ms.is_none() && !boundary.load(Ordering::Acquire) {
            first_byte_ms = Some(elapsed_ms(started));
        }
        // #637: 完整计数；头部保留到上限为止，之后的字节丢弃。读取
        // 循环本身不受上限影响（见函数文档）。
        total_bytes += n as u64;
        if head.len() < max_bytes {
            let keep = (max_bytes - head.len()).min(n);
            head.extend_from_slice(&chunk[..keep]);
        }
    }
    Ok(PipeCapture {
        hit_cap: total_bytes > max_bytes as u64,
        head,
        total_bytes,
        first_byte_ms,
    })
}

#[cfg(test)]
mod tests {
    use tokio::io::AsyncWriteExt;

    use super::*;

    async fn read_all(data: &[u8], boundary: Arc<AtomicBool>, cap: usize) -> PipeCapture {
        let mut pipe: &[u8] = data;
        let stop = CancellationToken::new();
        read_with_first_byte(&mut pipe, Instant::now(), boundary, cap, stop)
            .await
            .unwrap()
    }

    #[tokio::test]
    async fn read_with_first_byte_capture_cases() {
        // Covers past/exact/chunk-boundary caps and the post-boundary first
        // byte; every case still retains the head and counts the full stream.
        let late: Arc<AtomicBool> = Arc::default();
        late.store(true, Ordering::Release);
        for (name, data, cap, boundary, has_first_byte) in [
            ("past cap", vec![b'a'; 100], 30, Arc::default(), true),
            ("exact cap", vec![b'b'; 30], 30, Arc::default(), true),
            ("under cap", b"hello".to_vec(), 50, Arc::default(), true),
            ("chunk", vec![b'c'; 8_202], 8_192, Arc::default(), true),
            ("post-boundary", b"late".to_vec(), 50, late, false),
        ] {
            let capture = read_all(&data, boundary, cap).await;
            assert_eq!(capture.head, data[..cap.min(data.len())], "{name}");
            assert_eq!(capture.total_bytes, data.len() as u64, "{name}");
            assert_eq!(capture.hit_cap, data.len() > cap, "{name}");
            assert_eq!(capture.first_byte_ms.is_some(), has_first_byte, "{name}");
        }
    }

    #[tokio::test]
    async fn read_with_first_byte_stop_token_returns() -> anyhow::Result<()> {
        // #942: the writer end stays open (a leftover process holding the
        // pipe); the stop token must end the read with the bytes so far.
        let (mut reader, mut writer) = tokio::io::duplex(64);
        writer.write_all(b"done\n").await?;
        let stop = CancellationToken::new();
        let reader_stop = stop.clone();
        let task = tokio::spawn(async move {
            let boundary: Arc<AtomicBool> = Arc::default();
            read_with_first_byte(&mut reader, Instant::now(), boundary, 50, reader_stop).await
        });
        tokio::time::sleep(Duration::from_millis(50)).await;
        stop.cancel();
        let capture = tokio::time::timeout(Duration::from_secs(5), task).await???;
        assert_eq!(capture.head, b"done\n".to_vec());
        Ok(())
    }
}
