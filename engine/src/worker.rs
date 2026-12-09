use std::cell::Cell;
use std::io;
use std::net::TcpStream;
use std::rc::Rc;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use tokio::runtime::{Builder, LocalOptions, LocalRuntime};
use tokio::sync::Notify;
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};
use tokio::time::{Instant, sleep};

use crate::app::App;
use crate::clock::Clock;
use crate::connection;
use crate::database::Pool;
use crate::inprocess;

const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(5);

pub enum Job {
    Client(TcpStream),
    Request(inprocess::Request),
}

/// A thread that serves its own clients, with its own database connections.
pub struct Worker {
    sender: UnboundedSender<Job>,
    open: Arc<AtomicUsize>,
    thread: JoinHandle<()>,
}

impl Worker {
    pub fn start(app: Arc<App>) -> io::Result<Self> {
        let (sender, receiver) = unbounded_channel();
        let open = Arc::new(AtomicUsize::new(0));
        let open_in_thread = open.clone();
        let thread = thread::Builder::new()
            .name("another-worker".into())
            .spawn(move || {
                let runtime = local_runtime().expect("the worker runtime starts");
                runtime.block_on(work(receiver, app, open_in_thread));
            })?;
        Ok(Worker {
            sender,
            open,
            thread,
        })
    }

    pub fn open(&self) -> usize {
        self.open.load(Relaxed)
    }

    pub fn hand_over(&self, job: Job) {
        self.open.fetch_add(1, Relaxed);
        let _ = self.sender.send(job);
    }

    pub fn is_current_thread(&self) -> bool {
        self.thread.thread().id() == thread::current().id()
    }

    /// Lets the worker finish its open requests. The thread ends when it has.
    pub fn stop(self) -> JoinHandle<()> {
        self.thread
    }
}

pub fn local_runtime() -> io::Result<LocalRuntime> {
    Builder::new_current_thread()
        .enable_all()
        .build_local(LocalOptions::default())
}

async fn work(mut receiver: UnboundedReceiver<Job>, app: Arc<App>, open: Arc<AtomicUsize>) {
    let context = Rc::new(Context::new(app));
    while let Some(job) = receiver.recv().await {
        let context = context.clone();
        let open = open.clone();
        tokio::task::spawn_local(async move {
            match job {
                Job::Client(stream) => {
                    if let Ok(stream) = prepare(stream) {
                        connection::serve(stream, &context).await;
                    }
                }
                Job::Request(request) => request.run(&context).await,
            }
            open.fetch_sub(1, Relaxed);
        });
    }

    context.stop();
    let deadline = Instant::now() + SHUTDOWN_TIMEOUT;
    while open.load(Relaxed) > 0 && Instant::now() < deadline {
        sleep(Duration::from_millis(10)).await;
    }
}

fn prepare(stream: TcpStream) -> io::Result<tokio::net::TcpStream> {
    stream.set_nodelay(true)?;
    tokio::net::TcpStream::from_std(stream)
}

/// What all clients of one worker share.
pub struct Context {
    pub app: Arc<App>,
    pub clock: Clock,
    pub database: Option<Pool>,
    stopping: Cell<bool>,
    stop: Notify,
}

impl Context {
    pub fn new(app: Arc<App>) -> Self {
        let settings = app.database.clone();
        Context {
            clock: Clock::new(),
            database: settings.map(|settings| Pool::new(settings, app.queries.len())),
            stopping: Cell::new(false),
            stop: Notify::new(),
            app,
        }
    }

    /// Makes every connection close after its current request.
    fn stop(&self) {
        self.stopping.set(true);
        self.stop.notify_waiters();
    }

    pub fn is_stopping(&self) -> bool {
        self.stopping.get()
    }

    pub async fn stopped(&self) {
        if !self.stopping.get() {
            self.stop.notified().await;
        }
    }
}
