mod clock;
mod compiler;
mod connection;
mod database;
mod http;
mod inputs;
mod ir;
mod json;
mod response;
mod router;
mod scalar;
mod server;

use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;

use pyo3::exceptions::{PyKeyboardInterrupt, PyValueError};
use pyo3::prelude::*;

#[pyfunction]
#[pyo3(signature = (ir, host, port, workers = 0))]
fn serve(py: Python<'_>, ir: &str, host: &str, port: u16, workers: usize) -> PyResult<()> {
    let mut router = router::Router::from_ir(ir).map_err(PyValueError::new_err)?;
    let database = py
        .detach(|| server::check_database(&mut router))
        .map_err(PyValueError::new_err)?;
    with_signals(py, |signals| {
        py.detach(|| server::run(router, database, host, port, workers, signals))
    })
}

/// Python writes each signal's number to the stream given to `run`. Tokio's own
/// handlers are never removed, so SIGTERM would be ignored after `run`.
fn with_signals(
    py: Python<'_>,
    run: impl FnOnce(UnixStream) -> std::io::Result<()>,
) -> PyResult<()> {
    let (receiver, sender) = UnixStream::pair()?;
    receiver.set_nonblocking(true)?;
    sender.set_nonblocking(true)?;

    let module = py.import("signal")?;
    let handler = module.getattr("default_int_handler")?;
    let old_fd = module.call_method1("set_wakeup_fd", (sender.as_raw_fd(),))?;
    let interrupt = module.getattr("SIGINT")?;
    let terminate = module.getattr("SIGTERM")?;
    let old_interrupt = module.call_method1("signal", (&interrupt, &handler))?;
    let old_terminate = module.call_method1("signal", (&terminate, &handler))?;

    let result = run(receiver);

    // Python's handler ran as well, and would raise after a clean stop.
    let mut raised = Ok(());
    while let Err(error) = py.check_signals() {
        if !error.is_instance_of::<PyKeyboardInterrupt>(py) {
            raised = Err(error);
        }
    }
    module.call_method1("signal", (&interrupt, old_interrupt))?;
    module.call_method1("signal", (&terminate, old_terminate))?;
    module.call_method1("set_wakeup_fd", (old_fd,))?;
    result?;
    raised
}

#[pymodule]
fn another_engine(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(serve, module)?)
}
