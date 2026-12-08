use std::cell::Cell;
use std::io;
use std::net::TcpStream;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use tokio::io::AsyncReadExt;
use tokio::net::{TcpListener, UnixStream};
use tokio::runtime::{Builder, LocalOptions, LocalRuntime};
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};
use tokio::time::{Instant, sleep};

use crate::clock::Clock;
use crate::connection::{self, Context};
use crate::database::{self, Pool, Settings};
use crate::router::Router;

const SIGINT: u8 = 2;
const SIGTERM: u8 = 15;
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(5);

/// Returns how to connect, or `None` when no route has queries.
pub fn check_database(router: &mut Router) -> Result<Option<Settings>, String> {
    if router.queries.is_empty() {
        return Ok(None);
    }
    let runtime = local_runtime().map_err(|error| error.to_string())?;
    runtime
        .block_on(database::check(&mut router.queries))
        .map(Some)
}

fn local_runtime() -> io::Result<LocalRuntime> {
    Builder::new_current_thread()
        .enable_all()
        .build_local(LocalOptions::default())
}

/// Serves until SIGINT or SIGTERM arrives on `signals`.
pub fn run(
    router: Router,
    database: Option<Settings>,
    host: &str,
    port: u16,
    workers: usize,
    signals: std::os::unix::net::UnixStream,
) -> io::Result<()> {
    let count = match workers {
        0 => thread::available_parallelism()?.get(),
        count => count,
    };
    let runtime = Builder::new_current_thread().enable_all().build()?;
    let threads = runtime.block_on(accept(
        Arc::new(router),
        database,
        host,
        port,
        count,
        signals,
    ))?;
    for thread in threads {
        let _ = thread.join();
    }
    Ok(())
}

/// macOS does not balance SO_REUSEPORT, so one thread accepts for all workers.
async fn accept(
    router: Arc<Router>,
    database: Option<Settings>,
    host: &str,
    port: u16,
    count: usize,
    signals: std::os::unix::net::UnixStream,
) -> io::Result<Vec<JoinHandle<()>>> {
    let mut signals = UnixStream::from_std(signals)?;
    let listener = TcpListener::bind((host, port)).await?;
    let workers = (0..count)
        .map(|_| Worker::start(router.clone(), database.clone()))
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
            Ok(stream) => {
                let least_loaded = workers
                    .iter()
                    .min_by_key(|worker| worker.open.load(Relaxed));
                least_loaded
                    .expect("there is at least one worker")
                    .hand_over(stream);
            }
            // Usually out of file descriptors, so wait for some to close.
            Err(_) => sleep(Duration::from_millis(10)).await,
        }
    }

    // Dropping the senders tells every worker to stop.
    Ok(workers.into_iter().map(|worker| worker.thread).collect())
}

struct Worker {
    sender: UnboundedSender<TcpStream>,
    open: Arc<AtomicUsize>,
    thread: JoinHandle<()>,
}

impl Worker {
    fn start(router: Arc<Router>, database: Option<Settings>) -> io::Result<Self> {
        let (sender, receiver) = unbounded_channel();
        let open = Arc::new(AtomicUsize::new(0));
        let open_in_thread = open.clone();
        let thread = thread::Builder::new()
            .name("another-worker".into())
            .spawn(move || {
                let runtime = local_runtime().expect("the worker runtime starts");
                runtime.block_on(work(receiver, router, database, open_in_thread));
            })?;
        Ok(Worker {
            sender,
            open,
            thread,
        })
    }

    fn hand_over(&self, stream: TcpStream) {
        self.open.fetch_add(1, Relaxed);
        let _ = self.sender.send(stream);
    }
}

async fn work(
    mut receiver: UnboundedReceiver<TcpStream>,
    router: Arc<Router>,
    database: Option<Settings>,
    open: Arc<AtomicUsize>,
) {
    let context = Rc::new(Context {
        database: database.map(|settings| Pool::new(settings, router.queries.len())),
        router,
        clock: Clock::new(),
        busy: Cell::new(0),
    });

    while let Some(stream) = receiver.recv().await {
        let context = context.clone();
        let open = open.clone();
        tokio::task::spawn_local(async move {
            if let Ok(stream) = prepare(stream) {
                connection::serve(stream, &context).await;
            }
            open.fetch_sub(1, Relaxed);
        });
    }

    let deadline = Instant::now() + SHUTDOWN_TIMEOUT;
    while context.busy.get() > 0 && Instant::now() < deadline {
        sleep(Duration::from_millis(10)).await;
    }
}

fn prepare(stream: TcpStream) -> io::Result<tokio::net::TcpStream> {
    stream.set_nodelay(true)?;
    tokio::net::TcpStream::from_std(stream)
}
