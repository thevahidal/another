use std::io;
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Duration;

use tokio::net::TcpListener;
use tokio::sync::Notify;
use tokio::time::sleep;

use crate::app::App;
use crate::worker::{Job, Worker, local_runtime};

/// Serves until `stop` is notified.
pub fn run(
    app: App,
    host: &str,
    port: u16,
    workers: usize,
    stop: Arc<Notify>,
) -> io::Result<()> {
    let count = match workers {
        0 => thread::available_parallelism()?.get(),
        count => count,
    };
    let accepting = accept(Arc::new(app), host, port, count, stop);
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
    stop: Arc<Notify>,
) -> io::Result<Vec<JoinHandle<()>>> {
    let listener = TcpListener::bind((host, port)).await?;
    let workers = (0..count)
        .map(|_| Worker::start(app.clone()))
        .collect::<io::Result<Vec<_>>>()?;

    loop {
        let accepted = tokio::select! {
            accepted = listener.accept() => accepted.and_then(|(stream, _)| stream.into_std()),
            () = stop.notified() => break,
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
