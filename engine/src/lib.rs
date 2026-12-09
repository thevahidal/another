mod app;
mod clock;
mod compiler;
mod connection;
mod data;
mod database;
mod formats;
mod frame;
mod http;
mod inprocess;
mod inputs;
mod ir;
mod json;
mod response;
mod router;
mod server;
mod worker;

use std::io::Write;
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;

use pyo3::exceptions::{PyKeyboardInterrupt, PyValueError};
use pyo3::prelude::*;

#[pyfunction]
#[pyo3(signature = (ir, host, port, workers = 0))]
fn serve(py: Python<'_>, ir: &str, host: &str, port: u16, workers: usize) -> PyResult<()> {
    let app = load(py, ir, None, false)?;
    with_signals(py, |signals| {
        py.detach(|| server::run(app, host, port, workers, signals))
    })
}

fn load(py: Python<'_>, ir: &str, url: Option<&str>, rollback: bool) -> PyResult<app::App> {
    py.detach(|| app::App::load(ir, url, rollback))
        .map_err(PyValueError::new_err)
}

/// Control characters are escaped, because a problem can quote a request's values.
fn log(subject: &str, problem: &str) {
    let mut line = format!("{subject}: ");
    for character in problem.chars() {
        if character.is_control() {
            line.extend(character.escape_debug());
        } else {
            line.push(character);
        }
    }
    // `eprintln` would panic when stderr is closed.
    let _ = writeln!(std::io::stderr(), "{line}");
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
    module.add_class::<inprocess::Engine>()?;
    module.add_function(wrap_pyfunction!(serve, module)?)
}
