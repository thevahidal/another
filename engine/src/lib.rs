mod clock;
mod connection;
mod http;
mod response;
mod router;
mod server;

use pyo3::exceptions::{PyKeyboardInterrupt, PyValueError};
use pyo3::prelude::*;

#[pyfunction]
#[pyo3(signature = (ir, host, port, workers = 0))]
fn serve(py: Python<'_>, ir: &str, host: &str, port: u16, workers: usize) -> PyResult<()> {
    let router = router::Router::from_ir(ir).map_err(PyValueError::new_err)?;
    py.detach(|| server::run(router, host, port, workers))?;

    // Python's SIGINT handler runs too, and would raise after a clean stop.
    match py.check_signals() {
        Err(error) if error.is_instance_of::<PyKeyboardInterrupt>(py) => Ok(()),
        result => result,
    }
}

#[pymodule]
fn another_engine(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(serve, module)?)
}
