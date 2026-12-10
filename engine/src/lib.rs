mod app;
mod backend;
mod checks;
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
mod native;
mod response;
mod router;
mod schema;
mod server;
mod worker;

#[global_allocator]
static ALLOCATOR: mimalloc::MiMalloc = mimalloc::MiMalloc;

use std::io::Write;
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use pyo3::exceptions::{PyKeyboardInterrupt, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use tokio::sync::Notify;

/// The problem with a `Pattern`, in the syntax the engine uses, or `None` if it is fine.
#[pyfunction]
fn check_pattern(pattern: &str) -> Option<String> {
    regex::Regex::new(pattern)
        .err()
        .map(|error| error.to_string())
}

/// The tables of a database as JSON.
#[pyfunction]
fn read_schema(py: Python<'_>, database: &str) -> PyResult<String> {
    py.detach(|| schema::read(database))
        .map_err(PyValueError::new_err)
}

/// Makes changes to the tables: SQL statements for Postgres, native changes as JSON.
#[pyfunction]
fn change_schema(py: Python<'_>, database: &str, changes: &str) -> PyResult<()> {
    py.detach(|| schema::change(database, changes))
        .map_err(PyValueError::new_err)
}

#[pyfunction]
#[pyo3(signature = (ir, host, port, workers = 0, database = None, pool = None))]
fn serve(
    py: Python<'_>,
    ir: &str,
    host: &str,
    port: u16,
    workers: usize,
    database: Option<&str>,
    pool: Option<usize>,
) -> PyResult<()> {
    let app = load(py, ir, database, pool, false)?;
    let host = host.to_owned();
    let stop = Arc::new(Notify::new());
    let server = {
        let stop = stop.clone();
        thread::spawn(move || server::run(app, &host, port, workers, stop))
    };
    let waited = with_signals(py, || {
        while !server.is_finished() {
            py.detach(|| thread::sleep(Duration::from_millis(50)));
            py.check_signals()?;
        }
        Ok(())
    });
    // Also when Python raised something else than an interrupt.
    stop.notify_one();
    py.detach(|| server.join())
        .map_err(|_| PyRuntimeError::new_err("the server thread panicked"))??;
    waited
}

fn load(
    py: Python<'_>,
    ir: &str,
    url: Option<&str>,
    pool: Option<usize>,
    rollback: bool,
) -> PyResult<app::App> {
    py.detach(|| app::App::load(ir, url, pool, rollback))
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

/// Ctrl-C and SIGTERM stop the server cleanly. Python's own handlers raise `KeyboardInterrupt`, which ends the wait.
fn with_signals(py: Python<'_>, wait: impl FnOnce() -> PyResult<()>) -> PyResult<()> {
    let module = py.import("signal")?;
    let handler = module.getattr("default_int_handler")?;
    let interrupt = module.getattr("SIGINT")?;
    let terminate = module.getattr("SIGTERM")?;
    let old_interrupt = module.call_method1("signal", (&interrupt, &handler))?;
    let old_terminate = module.call_method1("signal", (&terminate, &handler))?;

    let result = wait();

    module.call_method1("signal", (&interrupt, old_interrupt))?;
    module.call_method1("signal", (&terminate, old_terminate))?;
    match result {
        Err(error) if error.is_instance_of::<PyKeyboardInterrupt>(py) => Ok(()),
        result => result,
    }
}

#[pymodule]
fn another_engine(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<inprocess::Engine>()?;
    module.add_function(wrap_pyfunction!(check_pattern, module)?)?;
    module.add_function(wrap_pyfunction!(read_schema, module)?)?;
    module.add_function(wrap_pyfunction!(change_schema, module)?)?;
    module.add_function(wrap_pyfunction!(serve, module)?)
}
