use std::process;
use std::sync::{Arc, Mutex};

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use tokio::io::{AsyncReadExt, AsyncWriteExt, duplex, split};

use crate::connection;
use crate::worker::{Context, Job, Worker};

const STREAM_SIZE: usize = 64 * 1024;

/// Answers HTTP requests from Python in the same process, without a port.
#[pyclass(frozen)]
pub struct Engine {
    worker: Mutex<Option<Worker>>,
    process: u32,
}

impl Engine {
    /// A forked child inherits the engine, but not its thread.
    fn is_inherited(&self) -> bool {
        self.process != process::id()
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        // Dropping the worker would wake a thread that does not exist here.
        if self.is_inherited() {
            std::mem::forget(std::mem::take(&mut self.worker));
        }
    }
}

#[pymethods]
impl Engine {
    /// With `rollback`, everything is one transaction that `close` rolls back.
    #[new]
    #[pyo3(signature = (ir, database = None, pool = None, rollback = false))]
    fn new(
        py: Python<'_>,
        ir: &str,
        database: Option<&str>,
        pool: Option<usize>,
        rollback: bool,
    ) -> PyResult<Self> {
        let app = crate::load(py, ir, database, pool, rollback)?;
        let worker = Worker::start(Arc::new(app))?;
        Ok(Engine {
            worker: Some(worker).into(),
            process: process::id(),
        })
    }

    /// Calls `done` with the response, in the engine's thread. The response is empty when
    /// the request was incomplete or the engine closed before answering.
    fn submit(&self, request: &[u8], done: Py<PyAny>) -> PyResult<()> {
        if self.is_inherited() {
            let message = "the engine belongs to another process";
            return Err(PyRuntimeError::new_err(message));
        }
        let worker = self.worker.lock().expect("no thread panics with the lock");
        let worker = worker
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("the engine is closed"))?;
        worker.hand_over(Job::Request(Request {
            bytes: request.to_vec(),
            reply: Reply(Some(done)),
        }));
        Ok(())
    }

    /// Waits for running requests, except in the engine's own thread, which answers them.
    fn close(&self, py: Python<'_>) {
        if self.is_inherited() {
            return;
        }
        let worker = self
            .worker
            .lock()
            .expect("no thread panics with the lock")
            .take();
        let Some(worker) = worker else {
            return;
        };
        let can_wait = !worker.is_current_thread();
        let thread = worker.stop();
        if can_wait {
            let _ = py.detach(|| thread.join());
        }
    }
}

pub struct Request {
    bytes: Vec<u8>,
    reply: Reply,
}

impl Request {
    /// Goes through the same code as a request from the network.
    pub async fn run(mut self, context: &Context) {
        let (near, far) = duplex(STREAM_SIZE);
        let client = async move {
            let (mut reader, mut writer) = split(near);
            let send = async {
                writer.write_all(&self.bytes).await?;
                writer.shutdown().await
            };
            let mut response = Vec::new();
            let _ = tokio::join!(send, reader.read_to_end(&mut response));
            self.reply.send(&response);
        };
        tokio::join!(client, connection::serve(far, context));
    }
}

/// Calls `done` exactly once, so that Python never waits for an abandoned request.
struct Reply(Option<Py<PyAny>>);

impl Reply {
    fn send(&mut self, response: &[u8]) {
        let Some(done) = self.0.take() else {
            return;
        };
        // Python may already be exiting.
        Python::try_attach(|py| {
            if let Err(error) = done.call1(py, (PyBytes::new(py, response),)) {
                error.write_unraisable(py, None);
            }
        });
    }
}

impl Drop for Reply {
    fn drop(&mut self) {
        self.send(b"");
    }
}
