use std::io;
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Duration;

use tokio::io::AsyncReadExt;
use tokio::net::{TcpListener, UnixStream};
use tokio::time::sleep;

use crate::app::App;
use crate::worker::{Job, Worker, local_runtime};

const SIGINT: u8 = 2;
const SIGTERM: u8 = 15;

/// Serves until SIGINT or SIGTERM arrives on `signals`.
pub fn run(
    app: App,
    host: &str,
    port: u16,
    workers: usize,
    signals: std::os::unix::net::UnixStream,
) -> io::Result<()> {
    let count = match workers {
        0 => thread::available_parallelism()?.get(),
        count => count,
    };
    let accepting = accept(Arc::new(app), host, port, count, signals);
    for thread in local_runtime()?.block_on(accepting)? {
        let _ = thread.join();
    }
    Ok(())
}

/// macOS does not balance SO_REUSEPORT, so one thread accepts for all workers.
async fn accept(
    app: Arc<App>,
    host: &str,
    port: u16,
    count: usize,
    signals: std::os::unix::net::UnixStream,
) -> io::Result<Vec<JoinHandle<()>>> {
    let mut signals = UnixStream::from_std(signals)?;
    let listener = TcpListener::bind((host, port)).await?;
    let workers = (0..count)
        .map(|_| Worker::start(app.clone()))
        .collect::<io::Result<Vec<_>>>()?;

    loop {
        let accepted = tokio::select! {
            accepted = listener.accept() => accepted.and_then(|(stream, _)| stream.into_std()),
            signal = signals.read_u8() => match signal? {
                SIGINT | SIGTERM => break,
                _ => continue,
            },
        };
        match accepted {
            Ok(stream) => workers
                .iter()
                .min_by_key(|worker| worker.open())
                .expect("there is at least one worker")
                .hand_over(Job::Client(stream)),
            // Usually out of file descriptors, so wait for some to close.
            Err(_) => sleep(Duration::from_millis(10)).await,
        }
    }
    Ok(workers.into_iter().map(Worker::stop).collect())
}
